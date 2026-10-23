"""Zerodha NSE equity intraday (MIS) charges and slippage model.

Rates from zerodha.com/charges (Equity intraday), checked 2026-10-11:
  brokerage   0.03% or ₹20 per executed order, whichever is lower
  STT         0.025% on the sell side
  NSE txn     0.00307% of turnover
  SEBI        ₹10 / crore (0.0001%)
  stamp duty  0.003% on the buy side
  GST         18% on (brokerage + SEBI + transaction charges)
Re-check the page before trusting backtest P&L; rates change.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CostModel:
    brokerage_rate: float = 0.0003
    brokerage_cap: float = 20.0
    stt_sell_rate: float = 0.00025
    exchange_txn_rate: float = 0.0000307
    sebi_rate: float = 0.000001
    stamp_buy_rate: float = 0.00003
    gst_rate: float = 0.18
    # Execution friction for market-style fills, in basis points of price, per side.
    slippage_bps: float = 3.0

    def order_charges(self, side: str, price: float, qty: int) -> float:
        turnover = price * qty
        brokerage = min(turnover * self.brokerage_rate, self.brokerage_cap)
        txn = turnover * self.exchange_txn_rate
        sebi = turnover * self.sebi_rate
        gst = (brokerage + txn + sebi) * self.gst_rate
        stt = turnover * self.stt_sell_rate if side == "sell" else 0.0
        stamp = turnover * self.stamp_buy_rate if side == "buy" else 0.0
        return brokerage + txn + sebi + gst + stt + stamp

    def slipped(self, side: str, price: float) -> float:
        """Price after adverse slippage: buys fill higher, sells fill lower."""
        adj = price * self.slippage_bps / 10_000
        return price + adj if side == "buy" else price - adj
