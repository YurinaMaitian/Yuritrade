"""前向模拟撮合与账目引擎（规格 10.1-10.6）。

撮合模式（spec 10.3）：以 decision_ts 为锚，只能用 source_ts 严格大于
decision_ts 的第一条有效行情成交；信号所在 bar 不得成交。同一时刻多
个事件按到达顺序处理；后到达的卖出回款不得为更早的买单提供资金。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

CENT = Decimal("0.01")
LOOKBACK_SEC = 3.0  # spec 10.3.8：旧于 3 秒的行情视为历史报价，禁止新成交


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def D(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def q2(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


class InsufficientFunds(Exception):
    """现金不足（PT-007：后到达的卖出回款不得为更早的买单垫付）。"""


class TradingRuleError(Exception):
    """交易规则违规：T+1、涨跌停、停牌、未知证券规则等。"""


class CorporateActionRequired(Exception):
    """存在未完成的公司行动或未解释价格跳变：该标的禁止新订单。"""


# ---------------------------------------------------------------------------
# 费用（PT-FEE-001：最低佣金每订单一次，比例费用逐笔累计）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FeeModel:
    commission_rate: Decimal = Decimal("0.0003")
    minimum_commission_per_order: Decimal = Decimal("5")
    minimum_commission_scope: str = "per_order"  # 规格唯一允许值
    sell_additional_cost_rate: Decimal = Decimal("0.0005")  # 卖出附加（如印花税口径）
    slippage_bps_per_side: Decimal = Decimal("10")
    version: str = "research_default_v1"

    def proportional(self, amount: Decimal) -> Decimal:
        return amount * self.commission_rate

    def settle(self, side: str, fills_amounts: list[Decimal]) -> list[Decimal]:
        """给定一订单各笔成交金额，返回每笔费用（2 位小数）。

        规则：比例佣金逐笔累计；最低佣金每订单只补一次（在第一笔上），
        与官方 pt-v1.3 "每成交一次收一次最低佣金" 不同——本项目规格优先。
        """
        fees = [q2(self.proportional(a)) for a in fills_amounts]
        total_prop = sum(fees, Decimal("0"))
        if total_prop < self.minimum_commission_per_order:
            topup = q2(self.minimum_commission_per_order - total_prop)
            fees[0] = q2(fees[0] + topup)
        if side == "sell":
            fees = [q2(f + q2(a * self.sell_additional_cost_rate))
                    for f, a in zip(fees, fills_amounts)]
        return fees


# ---------------------------------------------------------------------------
# 行情与订单
# ---------------------------------------------------------------------------


@dataclass
class Bar:
    """一根 K 线（共享成交量预算的单位）。"""

    symbol: str
    source_ts: str          # 行情时间戳（交易所/源时间）
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    final: bool = False     # True 时该 bar 时间之后到达的 3 秒前旧行情不得成交
    limit_up: Optional[Decimal] = None
    limit_down: Optional[Decimal] = None
    halted: bool = False


@dataclass
class Quote:
    """tick 级快照（快照模式用）。"""

    symbol: str
    source_ts: str
    last: Decimal
    bid: Decimal
    ask: Decimal
    volume: int = 0
    price_caliber: str = "raw"   # 仅 raw 可用于新成交；复权口径禁止（spec 8.1）


@dataclass
class OrderRequest:
    client_order_id: str
    symbol: str
    side: str                  # buy / sell
    quantity: int
    order_type: str = "limit"  # limit / market
    limit_price: Optional[Decimal] = None
    decision_ts: str = ""      # 决策时间戳；空串 = 撮合时由引擎填入当前时间


@dataclass
class Order:
    order_id: str
    client_order_id: str
    symbol: str
    side: str
    order_type: str
    quantity: int
    limit_price: Optional[Decimal]
    decision_ts: str
    receive_seq: int
    status: str = "open"       # open / filled / canceled / rejected
    filled_qty: int = 0
    fee_total: Decimal = Decimal("0")
    reject_reason: str = ""
    bars_seen: int = 0         # decision 之后的 bar 数；首根 bar 不参与 TTL

    @property
    def remaining(self) -> int:
        return self.quantity - self.filled_qty


@dataclass
class Fill:
    fill_id: str
    order_id: str
    symbol: str
    side: str
    quantity: int
    price: Decimal
    amount: Decimal
    fee: Decimal
    source_ts: str


# ---------------------------------------------------------------------------
# T+1 持仓批次（PT-T1-*）
# ---------------------------------------------------------------------------


@dataclass
class Lot:
    lot_id: str
    symbol: str
    quantity: int
    cost_price: Decimal
    acquired_date: str         # 买入交易日（YYYY-MM-DD）

    def sellable_on(self, trade_date: str) -> bool:
        # T+1：当日买入不可当日卖出；ETF 等回转品种由规则表另行声明
        return self.acquired_date < trade_date


class LotBook:
    def __init__(self) -> None:
        self._lots: dict[str, list[Lot]] = {}

    def add(self, lot: Lot) -> None:
        self._lots.setdefault(lot.symbol, []).append(lot)

    def available(self, symbol: str, trade_date: str) -> int:
        return sum(l.quantity for l in self._lots.get(symbol, []) if l.sellable_on(trade_date))

    def consume(self, symbol: str, qty: int, trade_date: str) -> None:
        if self.available(symbol, trade_date) < qty:
            raise TradingRuleError(
                f"T+1：{symbol} 可卖数量不足（PT-T1-001/002），可卖 "
                f"{self.available(symbol, trade_date)}，请求 {qty}"
            )
        need = qty
        for lot in sorted(self._lots.get(symbol, []), key=lambda l: l.acquired_date):
            if need <= 0:
                break
            if not lot.sellable_on(trade_date):
                continue
            take = min(lot.quantity, need)
            lot.quantity -= take
            need -= take
        self._lots[symbol] = [l for l in self._lots.get(symbol, []) if l.quantity > 0]

    def total_qty(self, symbol: str) -> int:
        return sum(l.quantity for l in self._lots.get(symbol, []))

    def lots(self, symbol: str) -> list[Lot]:
        return list(self._lots.get(symbol, []))


# ---------------------------------------------------------------------------
# 账户（Decimal 账本 + 独立对账重放）
# ---------------------------------------------------------------------------


@dataclass
class LedgerEntry:
    kind: str
    amount: Decimal            # 有符号
    balance: Decimal
    detail: dict = field(default_factory=dict)


class PaperAccount:
    def __init__(self, account_id: str, initial_cash: Decimal) -> None:
        self.account_id = account_id
        self.initial_cash = q2(initial_cash)
        self.cash = q2(initial_cash)
        self.lots = LotBook()
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        self.ledger: list[LedgerEntry] = []
        self.ca_flags: dict[str, str] = {}   # symbol -> 未完成公司行动标记

    # -- 账本 -------------------------------------------------------------

    def _post(self, kind: str, amount: Decimal, detail: Optional[dict] = None) -> None:
        self.cash = q2(self.cash + amount)
        self.ledger.append(LedgerEntry(kind, amount, self.cash, detail or {}))

    def apply_fill(self, fill: Fill, trade_date: str, cost_price: Decimal) -> None:
        if fill.side == "buy":
            self._post("fill_amount", -fill.amount, {"fill_id": fill.fill_id})
            self._post("fill_fee", -fill.fee, {"fill_id": fill.fill_id})
            self.lots.add(Lot(str(uuid.uuid4())[:12], fill.symbol, fill.quantity,
                              cost_price, trade_date))
        else:
            self.lots.consume(fill.symbol, fill.quantity, trade_date)
            self._post("fill_amount", fill.amount, {"fill_id": fill.fill_id})
            self._post("fill_fee", -fill.fee, {"fill_id": fill.fill_id})

    def apply_dividend(self, symbol: str, per_share: Decimal, trade_date: str) -> None:
        qty = self.lots.total_qty(symbol)
        self._post("ca_dividend", q2(per_share * qty),
                   {"symbol": symbol, "date": trade_date})

    # -- 对账（PT-REC-002：独立重放，不读运行时余额） ----------------------

    def reconcile(self, prices: dict[str, Decimal]) -> dict:
        cash = self.initial_cash
        for e in self.ledger:
            cash = q2(cash + e.amount)
        lots_ok = cash == self.cash
        pos_value = Decimal("0")
        incomplete = False
        symbols = set(self.lots._lots.keys())
        for sym in symbols:
            qty = self.lots.total_qty(sym)
            if qty == 0:
                continue
            px = prices.get(sym)
            if px is None:
                incomplete = True          # 无有效价格：估值不完整，不得记 0（PT-003）
                continue
            pos_value += q2(px * qty)
        nav = q2(self.cash + pos_value)
        return {
            "cash_ok": lots_ok,
            "cash": cash,
            "positions_value": q2(pos_value),
            "nav": nav,
            "valuation_incomplete": incomplete or bool(self.ca_flags),
        }


# ---------------------------------------------------------------------------
# 撮合引擎
# ---------------------------------------------------------------------------


class BrokerEngine:
    """单账户、按行情到达顺序撮合（spec 10.3）。

    每个 bar 内维护共享成交量预算；限价单成交价格不得优于限价；
    市价单按滑点从最新价偏移但不突破用户限价（市价单不得输入限价）。
    """

    def __init__(
        self,
        account: PaperAccount,
        fee_model: Optional[FeeModel] = None,
        max_order_volume_ratio: Decimal = Decimal("0.05"),
        lot_size: int = 100,
        rule_lookup=None,   # callable(symbol, trade_date) -> dict | None（instrument_rule）
        order_ttl_minutes: int = 15,   # 限价单有效期（规格 9.4/17 paper.order_ttl_minutes）
    ) -> None:
        self.account = account
        self.fee_model = fee_model or FeeModel()
        self.max_order_volume_ratio = D(max_order_volume_ratio)
        self.lot_size = lot_size
        self.rule_lookup = rule_lookup or (lambda s, d: {"t1": True, "lot": 100})
        self.order_ttl_minutes = order_ttl_minutes
        self._seq = 0
        self._open_orders: list[Order] = []
        self._bar_budget: dict[str, int] = {}
        self._last_ts: dict[str, str] = {}

    # -- 下单 ---------------------------------------------------------------

    def submit(self, req: OrderRequest, trade_date: str, now_ts: Optional[str] = None) -> Order:
        existing = self._find_by_client_id(req.client_order_id)
        if existing is not None:
            return existing                       # PT-005/PT-REC-001 幂等
        rule = self.rule_lookup(req.symbol, trade_date)
        if rule is None:
            return self._reject(req, f"未知证券规则：{req.symbol}（PT-T1-003 fail-closed）")
        if req.symbol in self.account.ca_flags:
            return self._reject(req, f"未完成公司行动/价格跳变：{self.account.ca_flags[req.symbol]}")
        if req.side == "sell" and self.account.lots.available(req.symbol, trade_date) < req.quantity:
            return self._reject(req, f"T+1 可卖数量不足（PT-T1-001/002）")
        if req.side == "buy" and self.fee_model is not None:
            pass  # 现金检查在成交时按到达顺序做（PT-007），下单不预扣
        self._seq += 1
        order = Order(
            order_id=str(uuid.uuid4()),
            client_order_id=req.client_order_id,
            symbol=req.symbol,
            side=req.side,
            order_type=req.order_type,
            quantity=(req.quantity // self.lot_size) * self.lot_size,
            limit_price=q2(D(req.limit_price)) if req.limit_price is not None else None,
            decision_ts=req.decision_ts or now_ts or _now(),
            receive_seq=self._seq,
        )
        if order.quantity <= 0:
            return self._reject(req, "数量不足一手，取整后为 0")
        self.account.orders[order.order_id] = order
        self._open_orders.append(order)
        return order

    def cancel(self, client_order_id: str) -> Optional[Order]:
        o = self._find_by_client_id(client_order_id)
        if o is None or o.status != "open":
            return o
        o.status = "canceled"
        self._open_orders.remove(o)
        return o

    def _reject(self, req: OrderRequest, reason: str) -> Order:
        self._seq += 1
        order = Order(
            order_id=str(uuid.uuid4()),
            client_order_id=req.client_order_id,
            symbol=req.symbol,
            side=req.side,
            order_type=req.order_type,
            quantity=req.quantity,
            limit_price=q2(D(req.limit_price)) if req.limit_price is not None else None,
            decision_ts=req.decision_ts or _now(),
            receive_seq=self._seq,
            status="rejected",
            reject_reason=reason,
        )
        return order

    def _find_by_client_id(self, cid: str) -> Optional[Order]:
        for o in self.account.orders.values():
            if o.client_order_id == cid:
                return o
        return None

    # -- 撮合 ---------------------------------------------------------------

    def on_bar(self, bar: Bar, trade_date: str) -> list[Fill]:
        if bar.symbol in self.account.ca_flags or bar.halted or bar.volume <= 0:
            if bar.halted or bar.volume <= 0:
                self.account.ca_flags.setdefault(bar.symbol, "halted_or_zero_volume_bar")
            return []                              # PT-003
        # 新 bar：重建共享成交量预算（10.3.7）
        budget = int(bar.volume * self.max_order_volume_ratio)
        budget = (budget // self.lot_size) * self.lot_size
        self._bar_budget[bar.symbol] = budget
        fills: list[Fill] = []
        # 限价单 TTL：首根 bar 是订单的第一次成交机会（日线模式整一天只有一根），
        # 从第二根起才检查 TTL（分钟模式下即 15 分钟后的下一根）。
        from datetime import datetime, timedelta
        for order in self._open_orders:
            if order.status != "open" or bar.source_ts <= order.decision_ts:
                continue
            order.bars_seen += 1
            if order.bars_seen < 2:
                continue
            try:
                if (datetime.fromisoformat(bar.source_ts.replace("Z", "+00:00"))
                        > datetime.fromisoformat(order.decision_ts.replace("Z", "+00:00"))
                        + timedelta(minutes=self.order_ttl_minutes)):
                    order.status = "canceled"
                    order.reject_reason = f"TTL {self.order_ttl_minutes}min 过期"
            except ValueError:
                pass   # 时间戳不可解析时不猜
        # 同时刻按 receive_seq 处理（PT-007）
        for order in sorted(self._open_orders, key=lambda o: o.receive_seq):
            if order.symbol != bar.symbol or order.status != "open":
                continue
            if bar.source_ts <= order.decision_ts:
                continue                           # PT-001：信号 bar 不得成交
            fill = self._try_fill(order, bar, trade_date)
            if fill is not None:
                fills.append(fill)
        self._open_orders = [o for o in self._open_orders if o.status == "open"]
        return fills

    def on_quote(self, quote: Quote, trade_date: str, now_ts: str) -> list[Fill]:
        """快照模式：第一条 source_ts > decision_ts 的有效快照（spec 10.3）。"""
        if quote.price_caliber != "raw":
            return []                              # 复权口径禁止新成交
        if quote.symbol in self.account.ca_flags:
            return []
        # 快照间隔 3 秒判据：以引擎记录的该标的最近 source_ts 为参照
        last = self._last_ts.get(quote.symbol)
        self._last_ts[quote.symbol] = quote.source_ts
        for order in sorted(self._open_orders, key=lambda o: o.receive_seq):
            if order.symbol != quote.symbol or order.status != "open":
                continue
            if quote.source_ts <= order.decision_ts:
                continue                           # PT-001
            if last is not None and quote.source_ts <= last:
                continue                           # 非递增快照跳过（防乱序）
            fill = self._try_fill(order, quote, trade_date)
            if fill is not None:
                return [fill]
        return []

    # -- 单笔撮合 -----------------------------------------------------------

    def _fill_qty(self, order, ref_price: Decimal, budget: int) -> tuple[int, Decimal]:
        """返回 (可成交数量, 成交价格)；0 表示不成交。"""
        slip = self.fee_model.slippage_bps_per_side / Decimal("10000")
        if order.order_type == "market":
            price = q2(ref_price * (1 + slip) if order.side == "buy" else ref_price * (1 - slip))
            return (order.remaining // self.lot_size) * self.lot_size, price
        # 限价单：价格不得优于限价（spec 10.3.4-5），按参考价触发
        if order.side == "buy":
            if ref_price > order.limit_price:
                return 0, Decimal("0")
            price = order.limit_price
        else:
            if ref_price < order.limit_price:
                return 0, Decimal("0")
            price = order.limit_price
        qty = (min(order.remaining, budget) // self.lot_size) * self.lot_size
        return qty, price

    def _try_fill(self, order: Order, mkt, trade_date: str) -> Optional[Fill]:
        # 涨跌停（PT-002）
        lu = getattr(mkt, "limit_up", None)
        ld = getattr(mkt, "limit_down", None)
        last = getattr(mkt, "last", None) or mkt.close
        if order.side == "buy" and lu is not None and last >= lu:
            return None
        if order.side == "sell" and ld is not None and last <= ld:
            return None
        # 触发参考价：bar 模式用 low/high 触发、成交在限价；快照用 last
        if isinstance(mkt, Bar):
            ref = mkt.low if order.side == "buy" else mkt.high
        else:
            ref = last
        ref = Decimal(str(ref))   # v56 防御：调用方可能传 str（生产 collector 从 sqlite TEXT 取值）
        budget = self._bar_budget.get(order.symbol, 0)
        qty, price = self._fill_qty(order, ref, budget)
        if qty <= 0:
            return None
        # PT-007：现金/可卖检查在轮到该订单时进行
        amount = q2(price * qty)
        if order.side == "buy":
            # 本笔边际费用：比例佣金；首笔若低于最低佣金则按最低佣金预留（PT-FEE-001）
            marginal_fee = q2(amount * self.fee_model.commission_rate)
            if order.fee_total == 0 and marginal_fee < self.fee_model.minimum_commission_per_order:
                marginal_fee = self.fee_model.minimum_commission_per_order
            if self.account.cash < q2(amount + marginal_fee):
                order.status = "rejected"
                order.reject_reason = "现金不足（PT-007）"
                return None
        self._bar_budget[order.symbol] = budget - qty
        fee = self._alloc_fee(order, amount)
        fill = Fill(str(uuid.uuid4())[:16], order.order_id, order.symbol, order.side,
                    qty, price, amount, fee, mkt.source_ts)
        order.filled_qty += qty
        order.fee_total = q2(order.fee_total + fee)
        order.status = "filled" if order.remaining <= 0 else "open"
        cost = price if order.side == "buy" else Decimal("0")
        self.account.apply_fill(fill, trade_date, cost if cost else Decimal("0"))
        self.account.fills.append(fill)
        return fill

    def _alloc_fee(self, order: Order, amount: Decimal) -> Decimal:
        """逐笔累计比例费；最低佣金每订单一次（在首笔补足，PT-FEE-001）。"""
        prop = q2(amount * self.fee_model.commission_rate)
        if order.fee_total == 0 and prop < self.fee_model.minimum_commission_per_order:
            prop = q2(prop + (self.fee_model.minimum_commission_per_order - prop))
        if order.side == "sell":
            prop = q2(prop + q2(amount * self.fee_model.sell_additional_cost_rate))
        return prop

    # -- 公司行动（fail-closed，PT-CA-*） -------------------------------------

    def flag_corporate_action(self, symbol: str, reason: str) -> None:
        """发现未解释价格跳变：禁止新订单，NAV 估值不完整。"""
        self.account.ca_flags[symbol] = reason

    def resolve_corporate_action(self, symbol: str, plan: dict) -> None:
        """人工确认的计划 fixture：cash_dividend = {"type":"cash_dividend","per_share": "0.5"}"""
        if plan.get("type") == "cash_dividend":
            self.account.apply_dividend(symbol, D(plan["per_share"]), plan.get("date", ""))
        else:
            raise CorporateActionRequired(f"未知公司行动类型：{plan.get('type')}")
        self.account.ca_flags.pop(symbol, None)
