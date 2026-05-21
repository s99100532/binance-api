#!/usr/bin/env python3
"""
Read CEX (Binance API) and Web3 multi-chain balances in USD.

CEX:  GET /sapi/v1/asset/wallet/balance  (API key + secret)
Web3: BSC, Ethereum (ETH/stETH), Solana (SOL) via chain RPC + Lista API on BSC

Set BINANCE_API_KEY / BINANCE_API_SECRET for CEX.
Set BSC_WALLET_ADDRESS (EVM), optional ETH_WALLET_ADDRESS, SOL_WALLET_ADDRESS.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import sys
import time
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

DEFAULT_BASE = "https://api.binance.com"
WALLET_BALANCE_PATH = "/sapi/v1/asset/wallet/balance"
DEFAULT_BSC_RPC = "https://bsc-dataseed.binance.org/"
DEFAULT_ETH_RPC = "https://ethereum.publicnode.com"
DEFAULT_SOL_RPC = "https://api.mainnet-beta.solana.com"

# Ethereum mainnet tokens
ETH_TOKENS: dict[str, str] = {
    "stETH": "0xae7ab96520DE3A18E5F1118Ad9349C7568ac2241",
    "wstETH": "0x7f39C581F595B53c5cb19bD0b3f8dA6c731E8dac",
}

ETH_PEGGED_SYMBOLS = frozenset({"STETH", "WSTETH"})

# Binance Web3 DeFi positions (not always visible via wallet RPC balanceOf)
WEB3_POSITIONS_URL = (
    "https://web3.binance.com/bapi/defi/v3/public/wallet-direct"
    "/buw/wallet/address/pnl/active-position-list/ai"
)
WEB3_API_HEADERS = {
    "clienttype": "web",
    "clientversion": "1.2.0",
    "Accept-Encoding": "identity",
    "User-Agent": "binance-web3/1.1 (binance-api)",
}
# Symbols primarily held in Binance Web3 DeFi (staking/LST), not plain wallet balance
BINANCE_DEFI_SYMBOLS = frozenset({"STETH", "WSTETH", "BNSOL", "SSOL"})
SOL_SPL_TOKENS: dict[str, str] = {
    "sSOL": "BNso1VUJnh4zcfpZa6986Ea66P6TCp59hvtNJ8b1X85",  # Binance BNSOL
}
SOL_PEGGED_SYMBOLS = frozenset({"SSOL", "BNSOL"})

# BSC mainnet tokens (symbol -> contract)
BSC_TOKENS: dict[str, str] = {
    "USDT": "0x55d398326f99059fF775485246999027B3197955",
    "USDC": "0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d",
    "BUSD": "0xe9e7CEA3DedcA5984780Bafc599bD69ADd087D56",
}

# Lista DAO on BSC — https://docs.bsc.lista.org
BSC_LISTA_TOKENS: dict[str, str] = {
    "LISTA": "0xFceB31A79F71AC9CBDCF853519c1b12D379EdC46",
    "lisUSD": "0x0782b6d8c4551b9760e74c0545a9bcd90bdc41e5",
    "slisBNB": "0xB0b84D294e0C75A6abe60171b70edEb2EFd14A1B",
    "clisBNB": "0x4b30fcaa7945fe9fdefd2895aae539ba102ed6f6",
}

STABLE_SYMBOLS = frozenset({"USDT", "USDC", "BUSD", "USD1", "lisUSD", "FDUSD"})
BNB_PEGGED_SYMBOLS = frozenset({"slisBNB", "clisBNB"})
LISTA_API_BASE = "https://api.lista.org"
# Locked LISTA (veLISTA) and Moolah auto-compound receipt token (separate assets)
VELISTA_CONTRACT = "0xd0C380D31DB43CD291E2bbE2Da2fD6dc877b87b3"
MOOLAH_TOKEN_CONTRACT = "0xbab528425edb1e0e36d3719bc3307d9c8cce8888"
MIN_LISTA_DISPLAY_USD = Decimal("0.0001")

EXCHANGE_WALLET_ORDER = (
    "Spot",
    "Funding",
    "Cross Margin",
    "Isolated Margin",
    "USDⓈ-M Futures",
    "COIN-M Futures",
    "Earn",
    "Options",
    "Trading Bots",
    "Copy Trading",
)

SELECTOR_BALANCE_OF = "0x70a08231"
SELECTOR_DECIMALS = "0x313ce567"
SELECTOR_TOTAL_SUPPLY = "0x18160ddd"
LISTA_TOKEN_CONTRACT = BSC_LISTA_TOKENS["LISTA"]
MIN_USD = Decimal("0.01")


# --- CEX ---


def sign_params(params: dict[str, Any], secret: str) -> str:
    query = urlencode(params)
    return hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()


def fetch_cex_wallet_balances(
    api_key: str,
    api_secret: str,
    *,
    base_url: str = DEFAULT_BASE,
    quote_asset: str = "USDT",
    recv_window: int = 5000,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {
        "quoteAsset": quote_asset,
        "timestamp": int(time.time() * 1000),
        "recvWindow": recv_window,
    }
    params["signature"] = sign_params(params, api_secret)

    url = f"{base_url.rstrip('/')}{WALLET_BALANCE_PATH}"
    response = requests.get(
        url,
        params=params,
        headers={"X-MBX-APIKEY": api_key},
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        raise RuntimeError(f"Unexpected CEX response: {data}")
    return data


# --- BSC RPC ---


def normalize_evm_address(address: str, *, chain: str = "EVM") -> str:
    addr = address.strip()
    if not addr.startswith("0x") or len(addr) != 42:
        raise ValueError(f"Invalid {chain} address: {address!r}")
    return addr


def resolve_bsc_address(explicit: str) -> str:
    if explicit.strip():
        raw = explicit.strip()
        if ":" in raw:
            chain, addr = raw.split(":", 1)
            if chain.strip() not in ("56", "bsc", "BSC"):
                raise ValueError("Only BSC (chain 56) is supported; use BSC_WALLET_ADDRESS=0x...")
            return normalize_evm_address(addr, chain="BSC")
        return normalize_evm_address(raw, chain="BSC")

    env_addr = os.environ.get("BSC_WALLET_ADDRESS", "").strip()
    if env_addr:
        return normalize_evm_address(env_addr, chain="BSC")

    legacy = os.environ.get("WEB3_ADDRESSES", "").strip()
    if legacy:
        first = legacy.split(",")[0].strip()
        if ":" in first:
            chain, addr = first.split(":", 1)
            if chain.strip() not in ("56", "bsc", "BSC"):
                raise ValueError("WEB3_ADDRESSES: only BSC (56) is supported")
            return normalize_evm_address(addr, chain="BSC")
        return normalize_evm_address(first, chain="BSC")

    raise ValueError(
        "Set BSC_WALLET_ADDRESS=0x... in .env (your BNB Smart Chain wallet address)"
    )


def resolve_eth_address(explicit: str) -> str | None:
    if explicit.strip():
        return normalize_evm_address(explicit.strip(), chain="Ethereum")

    env_addr = os.environ.get("ETH_WALLET_ADDRESS", "").strip()
    if env_addr:
        return normalize_evm_address(env_addr, chain="Ethereum")

    # Binance Web3 MPC uses the same 0x address on BSC and Ethereum
    bsc = os.environ.get("BSC_WALLET_ADDRESS", "").strip()
    if bsc:
        return normalize_evm_address(bsc, chain="Ethereum")

    return None


def resolve_sol_address(explicit: str) -> str | None:
    if explicit.strip():
        return explicit.strip()

    env_addr = os.environ.get("SOL_WALLET_ADDRESS", "").strip()
    if env_addr:
        return env_addr

    legacy = os.environ.get("WEB3_ADDRESSES", "").strip()
    for part in legacy.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            chain, addr = part.split(":", 1)
            if chain.strip().upper() in ("SOL", "SOLANA", "CT_501", "501"):
                return addr.strip()
        elif not part.startswith("0x"):
            return part

    return None


def parse_extra_tokens(raw: str) -> dict[str, str]:
    """Optional SYMBOL:0xContract,... added to default token list."""
    tokens = {**BSC_TOKENS, **BSC_LISTA_TOKENS}
    if not raw.strip():
        return tokens
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"Invalid BSC_TOKENS entry {part!r}; use SYMBOL:0xContract")
        symbol, contract = part.split(":", 1)
        tokens[symbol.strip().upper()] = normalize_evm_address(contract)
    return tokens


def parse_eth_extra_tokens(raw: str) -> dict[str, str]:
    tokens = dict(ETH_TOKENS)
    if not raw.strip():
        return tokens
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"Invalid ETH_TOKENS entry {part!r}; use SYMBOL:0xContract")
        symbol, contract = part.split(":", 1)
        tokens[symbol.strip()] = normalize_evm_address(contract, chain="Ethereum")
    return tokens


def rpc_call(rpc_url: str, method: str, params: list[Any]) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = requests.post(rpc_url, json=payload, timeout=30)
    response.raise_for_status()
    body = response.json()
    if "error" in body:
        err = body["error"]
        raise RuntimeError(f"RPC {method}: {err.get('message', err)}")
    return body["result"]


def pad_address(address: str) -> str:
    return address[2:].lower().zfill(64)


def eth_call(rpc_url: str, to: str, data: str) -> str:
    return rpc_call(rpc_url, "eth_call", [{"to": to, "data": data}, "latest"])


def get_native_evm_balance(rpc_url: str, address: str) -> Decimal:
    wei_hex = rpc_call(rpc_url, "eth_getBalance", [address, "latest"])
    return Decimal(int(wei_hex, 16)) / Decimal(10**18)


def get_erc20_balance_raw(rpc_url: str, token: str, wallet: str) -> int:
    data = SELECTOR_BALANCE_OF + pad_address(wallet)
    result = eth_call(rpc_url, token, data)
    if not result or result in ("0x", "0x0"):
        return 0
    return int(result, 16)


def get_erc20_total_supply_raw(rpc_url: str, token: str) -> int:
    result = eth_call(rpc_url, token, SELECTOR_TOTAL_SUPPLY)
    if not result or result in ("0x", "0x0"):
        return 0
    return int(result, 16)


def get_erc20_decimals(rpc_url: str, token: str) -> int:
    result = eth_call(rpc_url, token, SELECTOR_DECIMALS)
    if not result or result in ("0x", "0x0"):
        return 18
    return int(result, 16)


def fetch_ticker_price(symbol: str) -> Decimal:
    response = requests.get(
        f"{DEFAULT_BASE}/api/v3/ticker/price",
        params={"symbol": symbol},
        timeout=15,
    )
    response.raise_for_status()
    return Decimal(response.json()["price"])


def fetch_bnb_usd_price() -> Decimal:
    return fetch_ticker_price("BNBUSDT")


def fetch_eth_usd_price() -> Decimal:
    return fetch_ticker_price("ETHUSDT")


def fetch_sol_usd_price() -> Decimal:
    return fetch_ticker_price("SOLUSDT")


def fetch_lista_token_prices() -> dict[str, Decimal]:
    """USD prices for Lista ecosystem tokens from Lista API."""
    prices: dict[str, Decimal] = {}
    try:
        response = requests.get(f"{LISTA_API_BASE}/api/v2/price", timeout=15)
        response.raise_for_status()
        data = response.json().get("data") or {}
        for item in data.get("priceInfo") or []:
            sym = (item.get("token") or item.get("symbol") or "").upper()
            if sym:
                prices[sym] = Decimal(str(item.get("price") or "0"))
    except requests.RequestException:
        pass
    return prices


def fetch_binance_token_price(symbol: str) -> Decimal | None:
    pair = f"{symbol.upper()}USDT"
    try:
        return fetch_ticker_price(pair)
    except requests.RequestException:
        return None


def token_usd_value(
    symbol: str,
    qty: Decimal,
    *,
    bnb_price: Decimal,
    eth_price: Decimal,
    lista_prices: dict[str, Decimal],
) -> Decimal:
    sym = symbol.upper()
    if sym in STABLE_SYMBOLS:
        return qty
    if sym == "LISTA":
        price = lista_prices.get("LISTA") or fetch_binance_token_price("LISTA") or Decimal(0)
        return qty * price
    if sym in BNB_PEGGED_SYMBOLS:
        return qty * bnb_price
    if sym in ETH_PEGGED_SYMBOLS:
        price = fetch_binance_token_price(sym) or eth_price
        return qty * price
    price = lista_prices.get(sym) or fetch_binance_token_price(sym)
    if price is not None:
        return qty * price
    return qty


def format_qty(qty: Decimal) -> str:
    return f"{qty:.8f}".rstrip("0").rstrip(".")


def try_erc20_balance(
    rpc_url: str,
    contract: str,
    wallet: str,
) -> tuple[Decimal, int] | None:
    try:
        raw = get_erc20_balance_raw(rpc_url, contract, wallet)
        if raw == 0:
            return None
        decimals = get_erc20_decimals(rpc_url, contract)
        return Decimal(raw) / Decimal(10**decimals), decimals
    except RuntimeError:
        return None


def fetch_lista_protocol_holdings(wallet: str) -> list[dict[str, Any]]:
    """Lista Lending + CDP positions from api.lista.org (not in wallet ERC-20)."""
    holdings: list[dict[str, Any]] = []
    params = {"userAddress": wallet}

    try:
        market_resp = requests.get(
            f"{LISTA_API_BASE}/api/moolah/one/holding",
            params={**params, "type": "market"},
            timeout=20,
        )
        market_resp.raise_for_status()
        market_data = market_resp.json().get("data") or {}

        for pos in market_data.get("objs") or []:
            if (pos.get("chain") or "bsc") not in ("bsc", "BSC"):
                continue
            coll_usd = Decimal(str(pos.get("collateralUsd") or "0"))
            debt_usd = Decimal(str(pos.get("loanUsd") or "0"))
            net = coll_usd - debt_usd
            if net.copy_abs() < MIN_LISTA_DISPLAY_USD and coll_usd < MIN_USD:
                continue
            coll_sym = pos.get("collateralSymbol", "?")
            loan_sym = pos.get("loanSymbol", "?")
            holdings.append(
                {
                    "symbol": f"Lending {coll_sym}/{loan_sym}",
                    "chain": "Lista",
                    "balance": f"coll={pos.get('collateralAmount', 0)} debt={pos.get('loanAmount', 0)}",
                    "value_usd": net,
                    "lista_defi": True,
                }
            )

        for cdp in market_data.get("cdps") or []:
            coll_usd = Decimal(str(cdp.get("collateralUsd") or cdp.get("collateralValue") or "0"))
            debt_usd = Decimal(str(cdp.get("loanUsd") or cdp.get("borrowedUsd") or "0"))
            net = coll_usd - debt_usd
            if net.copy_abs() < MIN_LISTA_DISPLAY_USD and coll_usd < MIN_USD:
                continue
            coll_sym = cdp.get("collateralSymbol") or cdp.get("collateral") or "?"
            holdings.append(
                {
                    "symbol": f"CDP {coll_sym}/lisUSD",
                    "chain": "Lista",
                    "balance": str(cdp.get("collateralAmount") or cdp.get("collateral") or ""),
                    "value_usd": net,
                    "lista_defi": True,
                }
            )

        vault_resp = requests.get(
            f"{LISTA_API_BASE}/api/moolah/one/holding",
            params={**params, "type": "vault"},
            timeout=20,
        )
        vault_resp.raise_for_status()
        for vault in (vault_resp.json().get("data") or {}).get("objs") or []:
            assets_usd = Decimal(str(vault.get("assetsUsd") or "0"))
            if assets_usd < MIN_USD:
                continue
            name = vault.get("name") or vault.get("address", "Vault")[:10]
            holdings.append(
                {
                    "symbol": f"Vault {name}",
                    "chain": "Lista",
                    "balance": str(vault.get("assets") or ""),
                    "value_usd": assets_usd,
                    "lista_defi": True,
                }
            )
    except requests.RequestException:
        pass

    return holdings


def velista_locked_lista_amount(rpc_url: str, wallet: str) -> tuple[Decimal, Decimal] | None:
    """
    veLISTA balanceOf is voting power, not 1:1 LISTA.
    Underlying LISTA ≈ user_ve / total_ve_supply * LISTA held by veLISTA contract.
    """
    ve_raw = get_erc20_balance_raw(rpc_url, VELISTA_CONTRACT, wallet)
    if ve_raw == 0:
        return Decimal(0), Decimal(0)
    total_ve_raw = get_erc20_total_supply_raw(rpc_url, VELISTA_CONTRACT)
    lista_backing_raw = get_erc20_balance_raw(rpc_url, LISTA_TOKEN_CONTRACT, VELISTA_CONTRACT)
    if total_ve_raw == 0 or lista_backing_raw == 0:
        return None
    decimals = get_erc20_decimals(rpc_url, VELISTA_CONTRACT)
    ve_qty = Decimal(ve_raw) / Decimal(10**decimals)
    total_ve = Decimal(total_ve_raw) / Decimal(10**decimals)
    lista_decimals = get_erc20_decimals(rpc_url, LISTA_TOKEN_CONTRACT)
    lista_backing = Decimal(lista_backing_raw) / Decimal(10**lista_decimals)
    lista_locked = ve_qty / total_ve * lista_backing
    return lista_locked, ve_qty


def fetch_velista_holdings(rpc_url: str, wallet: str) -> list[dict[str, Any]]:
    """LISTA locked in veLISTA (governance / auto-compound), priced on underlying LISTA."""
    amounts = velista_locked_lista_amount(rpc_url, wallet)
    if amounts is None:
        return []
    lista_locked, ve_qty = amounts
    if lista_locked == 0:
        return []
    lista_prices = fetch_lista_token_prices()
    usd = token_usd_value(
        "LISTA",
        lista_locked,
        bnb_price=fetch_bnb_usd_price(),
        eth_price=fetch_eth_usd_price(),
        lista_prices=lista_prices,
    )
    if usd < MIN_LISTA_DISPLAY_USD:
        return []
    return [
        {
            "symbol": "veLISTA (locked LISTA)",
            "chain": "Lista",
            "balance": f"{format_qty(lista_locked)} LISTA ({format_qty(ve_qty)} ve)",
            "value_usd": usd,
            "lista_defi": True,
            "lista_autocompound": True,
        }
    ]


def fetch_binance_moolah_quote(bsc_wallet: str) -> tuple[Decimal, Decimal] | None:
    """Moolah token qty/price from Binance Web3 (for wallet-held Moolah ERC-20)."""
    try:
        response = requests.get(
            WEB3_POSITIONS_URL,
            params={"address": bsc_wallet, "chainId": "56", "offset": 0},
            headers=WEB3_API_HEADERS,
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("success"):
            return None
        for item in (body.get("data") or {}).get("list") or []:
            if str(item.get("symbol", "")).upper() == "MOOLAH":
                qty = Decimal(str(item.get("remainQty") or "0"))
                price = Decimal(str(item.get("price") or "0"))
                if qty > 0 and price > 0:
                    return qty, price
    except requests.RequestException:
        pass
    return None


def fetch_moolah_holdings(rpc_url: str, wallet: str) -> list[dict[str, Any]]:
    """
    Moolah ERC-20 in wallet (auto-compound receipt) — separate from veLISTA locked LISTA.
    Priced with Binance Web3 Moolah quote, not LISTA spot.
    """
    parsed = try_erc20_balance(rpc_url, MOOLAH_TOKEN_CONTRACT, wallet)
    if parsed is None:
        return []
    qty, _decimals = parsed
    if qty == 0:
        return []
    quote = fetch_binance_moolah_quote(wallet)
    if quote:
        _api_qty, price = quote
        usd = qty * price
    else:
        return []
    if usd < MIN_LISTA_DISPLAY_USD:
        return []
    return [
        {
            "symbol": "Moolah (auto-compound token)",
            "chain": "Lista",
            "balance": format_qty(qty),
            "value_usd": usd,
            "lista_defi": True,
            "lista_autocompound": True,
        }
    ]


def fetch_bsc_holdings(
    rpc_url: str,
    wallet: str,
    tokens: dict[str, str],
) -> list[dict[str, Any]]:
    holdings: list[dict[str, Any]] = []
    bnb_price = fetch_bnb_usd_price()
    lista_prices = fetch_lista_token_prices()
    lista_symbols = frozenset(BSC_LISTA_TOKENS)

    bnb_qty = get_native_evm_balance(rpc_url, wallet)
    bnb_usd = bnb_qty * bnb_price
    if bnb_usd >= MIN_USD:
        holdings.append(
            {
                "symbol": "BNB",
                "chain": "BSC",
                "balance": format_qty(bnb_qty),
                "value_usd": bnb_usd,
                "lista_defi": False,
                "binance_defi": False,
            }
        )

    eth_price = fetch_eth_usd_price()
    for symbol, contract in tokens.items():
        parsed = try_erc20_balance(rpc_url, contract, wallet)
        if parsed is None:
            continue
        qty, _decimals = parsed
        usd = token_usd_value(
            symbol, qty, bnb_price=bnb_price, eth_price=eth_price, lista_prices=lista_prices
        )
        min_usd = MIN_LISTA_DISPLAY_USD if symbol in lista_symbols else MIN_USD
        if usd < min_usd:
            continue
        holdings.append(
            {
                "symbol": symbol,
                "chain": "BSC",
                "balance": format_qty(qty),
                "value_usd": usd,
                "lista_defi": symbol in lista_symbols,
                "binance_defi": False,
            }
        )

    return holdings


def fetch_eth_holdings(
    rpc_url: str,
    wallet: str,
    extra_tokens: str,
) -> list[dict[str, Any]]:
    holdings: list[dict[str, Any]] = []
    eth_price = fetch_eth_usd_price()
    lista_prices = fetch_lista_token_prices()
    tokens = parse_eth_extra_tokens(extra_tokens)

    eth_qty = get_native_evm_balance(rpc_url, wallet)
    eth_usd = eth_qty * eth_price
    if eth_usd >= MIN_USD:
        holdings.append(
            {
                "symbol": "ETH",
                "chain": "ETH",
                "balance": format_qty(eth_qty),
                "value_usd": eth_usd,
                "lista_defi": False,
                "binance_defi": False,
            }
        )

    bnb_price = fetch_bnb_usd_price()
    for symbol, contract in tokens.items():
        parsed = try_erc20_balance(rpc_url, contract, wallet)
        if parsed is None:
            continue
        qty, _decimals = parsed
        usd = token_usd_value(
            symbol, qty, bnb_price=bnb_price, eth_price=eth_price, lista_prices=lista_prices
        )
        if usd < MIN_USD:
            continue
        holdings.append(
            {
                "symbol": symbol,
                "chain": "ETH",
                "balance": format_qty(qty),
                "value_usd": usd,
                "lista_defi": False,
            }
        )

    return holdings


def sol_rpc_call(rpc_url: str, method: str, params: list[Any]) -> Any:
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    response = requests.post(rpc_url, json=payload, timeout=30)
    response.raise_for_status()
    body = response.json()
    if "error" in body:
        err = body["error"]
        raise RuntimeError(f"Solana RPC {method}: {err.get('message', err)}")
    return body["result"]


def fetch_spl_token_balance(rpc_url: str, wallet: str, mint: str) -> Decimal:
    result = sol_rpc_call(
        rpc_url,
        "getTokenAccountsByOwner",
        [wallet, {"mint": mint}, {"encoding": "jsonParsed"}],
    )
    total = Decimal(0)
    for account in result.get("value") or []:
        info = account.get("account", {}).get("data", {}).get("parsed", {}).get("info", {})
        token_amount = info.get("tokenAmount", {})
        total += Decimal(str(token_amount.get("uiAmountString") or token_amount.get("uiAmount") or "0"))
    return total


def fetch_binance_web3_positions(chain_id: str, address: str, chain_label: str) -> list[dict[str, Any]]:
    """Positions from Binance Web3 DeFi (includes stETH, sSOL/BNSOL, etc.)."""
    holdings: list[dict[str, Any]] = []
    offset = 0

    while True:
        response = requests.get(
            WEB3_POSITIONS_URL,
            params={"address": address, "chainId": chain_id, "offset": offset},
            headers=WEB3_API_HEADERS,
            timeout=30,
        )
        response.raise_for_status()
        body = response.json()
        if not body.get("success"):
            raise RuntimeError(body.get("message") or "Binance Web3 API error")

        data = body.get("data") or {}
        items = data.get("list") or []
        if not items:
            break

        for item in items:
            qty = Decimal(str(item.get("remainQty") or "0"))
            price = Decimal(str(item.get("price") or "0"))
            usd = qty * price
            symbol = str(item.get("symbol") or "?")
            sym_key = symbol.upper()
            show_all = os.environ.get("BINANCE_DEFI_ALL", "").lower() in ("1", "true", "yes")
            if (
                not show_all
                and sym_key not in BINANCE_DEFI_SYMBOLS
                and sym_key not in SOL_PEGGED_SYMBOLS
            ):
                continue
            min_usd = MIN_LISTA_DISPLAY_USD if sym_key in BINANCE_DEFI_SYMBOLS else MIN_USD
            if usd < min_usd:
                continue
            display = "sSOL" if sym_key in SOL_PEGGED_SYMBOLS else symbol
            holdings.append(
                {
                    "symbol": display,
                    "chain": chain_label,
                    "balance": format_qty(qty),
                    "value_usd": usd,
                    "lista_defi": False,
                    "binance_defi": True,
                }
            )

        offset += len(items)
        if len(items) < 20:
            break

    return holdings


def merge_binance_defi_holdings(
    holdings: list[dict[str, Any]],
    defi_positions: list[dict[str, Any]],
) -> None:
    """Append DeFi positions; skip duplicates already covered by RPC wallet balance."""
    existing = {
        (h.get("chain"), str(h.get("symbol", "")).upper())
        for h in holdings
        if not h.get("binance_defi")
    }
    for pos in defi_positions:
        sym_key = str(pos.get("symbol", "")).upper()
        chain = pos.get("chain")
        if sym_key not in BINANCE_DEFI_SYMBOLS and (chain, sym_key) in existing:
            continue
        holdings.append(pos)


def fetch_sol_holdings(rpc_url: str, wallet: str, extra_mints: str) -> list[dict[str, Any]]:
    holdings: list[dict[str, Any]] = []
    sol_price = fetch_sol_usd_price()

    lamports = sol_rpc_call(rpc_url, "getBalance", [wallet]).get("value")
    if lamports is None:
        raise RuntimeError("Solana RPC: missing balance in response")

    sol_qty = Decimal(lamports) / Decimal(10**9)
    sol_usd = sol_qty * sol_price
    if sol_usd >= MIN_USD:
        holdings.append(
            {
                "symbol": "SOL",
                "chain": "SOL",
                "balance": format_qty(sol_qty),
                "value_usd": sol_usd,
                "lista_defi": False,
                "binance_defi": False,
            }
        )

    mints = dict(SOL_SPL_TOKENS)
    if extra_mints.strip():
        for part in extra_mints.split(","):
            part = part.strip()
            if not part or ":" not in part:
                continue
            symbol, mint = part.split(":", 1)
            mints[symbol.strip()] = mint.strip()

    for symbol, mint in mints.items():
        qty = fetch_spl_token_balance(rpc_url, wallet, mint)
        if qty == 0:
            continue
        usd = qty * sol_price
        if usd < MIN_USD:
            continue
        holdings.append(
            {
                "symbol": symbol,
                "chain": "SOL",
                "balance": format_qty(qty),
                "value_usd": usd,
                "lista_defi": False,
                "binance_defi": False,
            }
        )

    return holdings


def fetch_web3_all(
    *,
    bsc_rpc: str,
    bsc_wallet: str,
    bsc_extra_tokens: str,
    eth_rpc: str,
    eth_wallet: str | None,
    eth_extra_tokens: str,
    sol_rpc: str,
    sol_wallet: str | None,
) -> tuple[list[dict[str, Any]], str, dict[str, str], str | None]:
    holdings: list[dict[str, Any]] = []
    sources: list[str] = []
    addresses: dict[str, str] = {}
    errors: list[str] = []

    try:
        tokens = parse_extra_tokens(bsc_extra_tokens)
        holdings.extend(fetch_bsc_holdings(bsc_rpc, bsc_wallet, tokens))
        holdings.extend(fetch_lista_protocol_holdings(bsc_wallet))
        holdings.extend(fetch_velista_holdings(bsc_rpc, bsc_wallet))
        holdings.extend(fetch_moolah_holdings(bsc_rpc, bsc_wallet))
        addresses["BSC"] = bsc_wallet
        sources.append("BSC RPC + Lista API")
    except (ValueError, RuntimeError, requests.RequestException) as exc:
        errors.append(f"BSC: {exc}")

    if eth_wallet:
        try:
            holdings.extend(fetch_eth_holdings(eth_rpc, eth_wallet, eth_extra_tokens))
            addresses["ETH"] = eth_wallet
            sources.append("Ethereum RPC")
        except (ValueError, RuntimeError, requests.RequestException) as exc:
            errors.append(f"ETH: {exc}")

    if sol_wallet:
        try:
            sol_mints = os.environ.get("SOL_SPL_TOKENS", "")
            holdings.extend(fetch_sol_holdings(sol_rpc, sol_wallet, sol_mints))
            addresses["SOL"] = sol_wallet
            sources.append("Solana RPC")
        except (ValueError, RuntimeError, requests.RequestException) as exc:
            errors.append(f"SOL: {exc}")

    defi_sources: list[str] = []
    try:
        defi = fetch_binance_web3_positions("1", bsc_wallet, "ETH")
        merge_binance_defi_holdings(holdings, defi)
        if defi:
            defi_sources.append("ETH DeFi")
    except requests.RequestException as exc:
        errors.append(f"Binance Web3 ETH: {exc}")

    try:
        defi = fetch_binance_web3_positions("56", bsc_wallet, "BSC")
        merge_binance_defi_holdings(holdings, defi)
        if defi:
            defi_sources.append("BSC DeFi")
    except requests.RequestException as exc:
        errors.append(f"Binance Web3 BSC: {exc}")

    if sol_wallet:
        try:
            defi = fetch_binance_web3_positions("CT_501", sol_wallet, "SOL")
            merge_binance_defi_holdings(holdings, defi)
            if defi:
                defi_sources.append("SOL DeFi")
        except requests.RequestException as exc:
            errors.append(f"Binance Web3 SOL: {exc}")

    if defi_sources:
        sources.append("Binance Web3 API (" + ", ".join(defi_sources) + ")")

    source = ", ".join(sources) if sources else ""
    error_msg = "; ".join(errors) if errors and not holdings else None
    if errors and holdings:
        error_msg = f"Partial errors: {'; '.join(errors)}"

    return holdings, source, addresses, error_msg


# --- Formatting ---


def quote_label(quote_asset: str) -> str:
    return "USD" if quote_asset.upper() in ("USDT", "USDC", "BUSD", "USD") else quote_asset


def format_usd(amount: Decimal | str, label: str = "USD") -> str:
    value = Decimal(str(amount))
    if value.copy_abs() < Decimal("0.01") and value != 0:
        return f"{value} {label}"
    return f"{value:.2f} {label}"


def wallet_balance_amount(wallet: dict[str, Any]) -> Decimal:
    return Decimal(wallet.get("balance", "0") or "0")


def should_show_wallet(wallet: dict[str, Any]) -> bool:
    if wallet.get("activate"):
        return True
    return wallet_balance_amount(wallet) != 0


def sort_exchange_wallets(wallets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {name: idx for idx, name in enumerate(EXCHANGE_WALLET_ORDER)}

    def sort_key(w: dict[str, Any]) -> tuple[int, str]:
        name = w.get("walletName", "")
        return (order.get(name, len(EXCHANGE_WALLET_ORDER)), name)

    return sorted(wallets, key=sort_key)


def print_cex_section(
    wallets: list[dict[str, Any]],
    quote_asset: str,
    *,
    show_zero: bool,
) -> Decimal:
    label = quote_label(quote_asset)
    total = Decimal(0)
    shown = 0

    print("CEX (Binance API — exchange accounts)")
    for w in sort_exchange_wallets(wallets):
        if not show_zero and not should_show_wallet(w):
            continue
        amount = wallet_balance_amount(w)
        total += amount
        shown += 1
        name = w.get("walletName", "?")
        active = "active" if w.get("activate") else "inactive"
        print(f"  {name:28} {format_usd(amount, label):>16}  ({active})")

    if shown == 0:
        print("  (no active exchange accounts)")
    else:
        print(f"  {'CEX total':28} {format_usd(total, label):>16}")
    return total


def print_web3_section(
    holdings: list[dict[str, Any]],
    source: str | None,
    error: str | None,
    addresses: dict[str, str],
) -> Decimal:
    print("\nWeb3 (BSC + Ethereum + Solana)")
    if error and not holdings:
        print(f"  Not available: {error}")
        print("\n  Setup in .env:", file=sys.stderr)
        print("    BSC_WALLET_ADDRESS=0x...", file=sys.stderr)
        print("    ETH_WALLET_ADDRESS=0x...  (optional, defaults to BSC address)", file=sys.stderr)
        print("    SOL_WALLET_ADDRESS=...     (Solana base58 address)", file=sys.stderr)
        return Decimal(0)

    if source:
        print(f"  Source: {source}")
    if error:
        print(f"  Note: {error}")
    for chain, addr in addresses.items():
        print(f"  {chain} address: {addr}")

    lista_wallet = [
        h
        for h in holdings
        if h.get("lista_defi") and h.get("chain") == "BSC" and not h.get("lista_autocompound")
    ]
    lista_autocompound = [h for h in holdings if h.get("lista_autocompound")]
    lista_protocol = [
        h
        for h in holdings
        if h.get("lista_defi") and h.get("chain") == "Lista" and not h.get("lista_autocompound")
    ]
    binance_defi = [h for h in holdings if h.get("binance_defi")]

    total = Decimal(0)

    def print_rows(rows: list[dict[str, Any]], label: str) -> Decimal:
        if not rows:
            return Decimal(0)
        print(f"\n  {label}")
        subtotal = Decimal(0)
        for h in sorted(rows, key=lambda x: (-x["value_usd"], x["symbol"])):
            subtotal += h["value_usd"]
            chain = h.get("chain", "?")
            sym = h["symbol"][:28]
            bal = h.get("balance", "")
            print(f"    {sym:28} ({chain:6}) {format_usd(h['value_usd']):>14}  {bal}")
        print(f"    {'Subtotal':28}         {format_usd(subtotal):>14}")
        return subtotal

    for chain in ("BSC", "ETH", "SOL"):
        rows = [
            h
            for h in holdings
            if not h.get("lista_defi")
            and not h.get("binance_defi")
            and h.get("chain") == chain
        ]
        labels = {
            "BSC": "BSC wallet (BNB, USDT, Lista tokens, …)",
            "ETH": "Ethereum wallet (ETH, ERC-20, …)",
            "SOL": "Solana wallet (SOL, SPL, …)",
        }
        total += print_rows(rows, labels[chain])

    total += print_rows(
        binance_defi,
        "Binance Web3 DeFi (stETH, sSOL/BNSOL, staking positions)",
    )
    lista_defi = lista_wallet + lista_autocompound + lista_protocol
    total += print_rows(
        lista_defi,
        "Lista DeFi (BSC wallet, auto-compound, protocol)",
    )

    if not holdings:
        print("  (no on-chain balances found)")
    else:
        print(f"\n  {'Web3 total':28} {format_usd(total):>16}")
    return total


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Read CEX (Binance API) and Web3 (BSC, ETH, SOL) balances."
    )
    parser.add_argument("--list-all", action="store_true", help="List CEX wallets only")
    parser.add_argument("--quote-asset", default=os.environ.get("QUOTE_ASSET", "USDT"))
    parser.add_argument("--show-zero-exchange", action="store_true")
    parser.add_argument("--skip-web3", action="store_true", help="Only fetch CEX")
    parser.add_argument(
        "--bsc-address",
        default="",
        help="BSC wallet 0x... (overrides BSC_WALLET_ADDRESS env)",
    )
    parser.add_argument(
        "--bsc-rpc",
        default=os.environ.get("BSC_RPC_URL", DEFAULT_BSC_RPC),
        help=f"BSC JSON-RPC URL (default: {DEFAULT_BSC_RPC})",
    )
    parser.add_argument(
        "--eth-address",
        default="",
        help="Ethereum wallet 0x... (overrides ETH_WALLET_ADDRESS / BSC address)",
    )
    parser.add_argument(
        "--eth-rpc",
        default=os.environ.get("ETH_RPC_URL", DEFAULT_ETH_RPC),
        help=f"Ethereum JSON-RPC URL (default: {DEFAULT_ETH_RPC})",
    )
    parser.add_argument(
        "--sol-address",
        default="",
        help="Solana wallet base58 address (overrides SOL_WALLET_ADDRESS)",
    )
    parser.add_argument(
        "--sol-rpc",
        default=os.environ.get("SOL_RPC_URL", DEFAULT_SOL_RPC),
        help=f"Solana JSON-RPC URL (default: {DEFAULT_SOL_RPC})",
    )
    args = parser.parse_args()

    api_key = os.environ.get("BINANCE_API_KEY", "").strip()
    api_secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    if not api_key or not api_secret:
        print("Missing BINANCE_API_KEY or BINANCE_API_SECRET.", file=sys.stderr)
        return 1

    base_url = os.environ.get("BINANCE_API_BASE", DEFAULT_BASE).strip()

    try:
        cex_wallets = fetch_cex_wallet_balances(
            api_key,
            api_secret,
            base_url=base_url,
            quote_asset=args.quote_asset,
        )
    except requests.HTTPError as exc:
        body = exc.response.text if exc.response is not None else ""
        print(f"CEX API error: {exc}\n{body}", file=sys.stderr)
        return 1
    except requests.RequestException as exc:
        print(f"CEX request failed: {exc}", file=sys.stderr)
        return 1

    if args.list_all:
        print(f"CEX wallets (quoted in {args.quote_asset}):\n")
        for w in cex_wallets:
            print(
                f"  {w.get('walletName', '?'):30} {w.get('balance', '0'):>20}  "
                f"active={'yes' if w.get('activate') else 'no'}"
            )
        return 0

    print(f"Balances (CEX quote: {args.quote_asset}; Web3: USD via chain RPC)\n")

    cex_total = print_cex_section(
        cex_wallets,
        args.quote_asset,
        show_zero=args.show_zero_exchange,
    )

    web3_total = Decimal(0)
    if not args.skip_web3:
        holdings: list[dict[str, Any]] = []
        source: str | None = None
        web3_error: str | None = None
        addresses: dict[str, str] = {}

        try:
            bsc_wallet = resolve_bsc_address(args.bsc_address)
            eth_wallet = resolve_eth_address(args.eth_address)
            sol_wallet = resolve_sol_address(args.sol_address)
            holdings, source, addresses, web3_error = fetch_web3_all(
                bsc_rpc=args.bsc_rpc.strip(),
                bsc_wallet=bsc_wallet,
                bsc_extra_tokens=os.environ.get("BSC_TOKENS", ""),
                eth_rpc=args.eth_rpc.strip(),
                eth_wallet=eth_wallet,
                eth_extra_tokens=os.environ.get("ETH_TOKENS", ""),
                sol_rpc=args.sol_rpc.strip(),
                sol_wallet=sol_wallet,
            )
        except ValueError as exc:
            web3_error = str(exc)

        web3_total = print_web3_section(holdings, source, web3_error, addresses)

    if not args.skip_web3 and (cex_total > 0 or web3_total > 0):
        combined = cex_total + web3_total
        print(f"\n{'Combined total (CEX + Web3)':28} {format_usd(combined):>16}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
