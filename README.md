# Binance CEX + multi-chain Web3 balance script

Fetches **CEX** (Binance API) and **Web3** balances on **BSC**, **Ethereum**, and **Solana**.

| Side | Chains | Config |
|------|--------|--------|
| **CEX** | Spot, Funding, … | `BINANCE_API_KEY`, `BINANCE_API_SECRET` |
| **Web3 BSC** | BNB, USDT, Lista tokens, Lista protocol | `BSC_WALLET_ADDRESS`, `BSC_RPC_URL` |
| **Web3 ETH** | ETH, stETH, wstETH | `ETH_WALLET_ADDRESS` (defaults to BSC `0x`) |
| **Web3 SOL** | SOL, **sSOL** (BNSOL) | `SOL_WALLET_ADDRESS` (base58) |

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

```env
BSC_WALLET_ADDRESS=0x...
SOL_WALLET_ADDRESS=...    # separate Solana address from the app
```

## Usage

```bash
python get_wallet_balances.py
python get_wallet_balances.py --skip-web3
python get_wallet_balances.py --sol-address YourSolAddress
```

## Default on-chain checks

**BSC:** BNB, USDT, USDC, BUSD, LISTA, lisUSD, slisBNB, clisBNB + **veLISTA** (locked LISTA) + **Moolah** token (auto-compound receipt, separate USD) + Lista lending API  

**Ethereum:** ETH (RPC) + **stETH** (Binance Web3 DeFi API — not in wallet `balanceOf`)  

**Solana:** SOL + **sSOL** (BNSOL) via RPC + Binance Web3 DeFi API (requires `SOL_WALLET_ADDRESS`)

**Binance Web3 DeFi API** also used for stETH / sSOL positions shown in the app under DeFi.

USD prices from Binance tickers and Web3 position API prices.
