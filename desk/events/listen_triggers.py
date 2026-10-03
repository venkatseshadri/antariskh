import logging
from typing import Dict

from desk.state.desk_state import desk
from desk.models.desk_phase import DeskPhase

logger = logging.getLogger("TradingDesk")


class ListenTriggers:
    """
    WebSocket event handler wrappers for the Risk Agent and Executioner.
    """

    def __init__(self, desk_ref=None):
        self._desk = desk_ref if desk_ref is not None else desk

    @staticmethod
    def _resolve_order_id(order_data: Dict) -> str:
        return order_data.get("order_id") or order_data.get("noid") or "?"

    @staticmethod
    def _resolve_order_type(order_data: Dict, dsk=None) -> str:
        d = dsk if dsk else desk
        tp = order_data.get("order_type", "")
        if tp:
            return tp
        noid = str(order_data.get("noid", ""))
        order_id = order_data.get("order_id", "")
        combined = f"{noid}{order_id}"
        if "TP" in combined:
            return "TP"
        if "SL" in combined:
            return "SL"
        for v in d.active_tp_orders.values():
            if v in combined or combined in v:
                return "TP"
        for v in d.active_sl_orders.values():
            if v in combined or combined in v:
                return "SL"
        return ""

    def on_order_update(self, order_data: Dict) -> dict:
        order_id = self._resolve_order_id(order_data)
        status = str(order_data.get("status", "")).upper()
        order_type = self._resolve_order_type(order_data, self._desk)
        d = self._desk

        if status != "COMPLETE":
            logger.debug(f"Order update: {order_id} → {status} (no action)")
            return {"event": "order_update", "action": "NONE", "order_id": order_id}

        d.record_order_complete(order_id, order_type)

        if order_type == "TP":
            d.positions_open = False
            cancelled = list(d.active_sl_orders.values())
            d.active_sl_orders.clear()
            logger.info(f"RISK TRIGGER: TP {order_id} COMPLETE → Kill SLs: {cancelled}")
            return {
                "event": "order_update",
                "trigger": "TP_COMPLETE",
                "action": "CANCEL_ALL_SL",
                "cancelled_orders": cancelled,
                "command": "CANCEL",
            }

        if order_type == "SL":
            d.positions_open = False
            cancelled = list(d.active_tp_orders.values())
            d.active_tp_orders.clear()
            logger.info(f"RISK TRIGGER: SL {order_id} COMPLETE → Kill TPs: {cancelled}")
            return {
                "event": "order_update",
                "trigger": "SL_COMPLETE",
                "action": "CANCEL_ALL_TP",
                "cancelled_orders": cancelled,
                "command": "CANCEL",
            }

        logger.debug(f"Order COMPLETE but not TP/SL: {order_id} ({order_type})")
        return {"event": "order_update", "action": "IGNORE", "order_id": order_id}

    @staticmethod
    def on_feed_update(tick_data: Dict) -> dict:
        ltp = float(tick_data.get("lp", 0))
        token = tick_data.get("token", "?")

        if token and ltp > 0:
            desk.latest_ltps[token] = ltp

        if not desk.positions_open:
            logger.debug(f"Feed: No open positions — ignoring tick {ltp}")
            return {
                "event": "feed_update",
                "action": "IGNORE",
                "reason": "no_positions",
            }

        if ltp < desk.highest_favorable:
            desk.highest_favorable = ltp

        handoff = desk.handoff
        if not handoff:
            return {"event": "feed_update", "action": "IGNORE", "reason": "no_handoff"}

        avg_entry = sum(handoff.entry_prices.values()) / max(len(handoff.entry_prices), 1)
        sl_level = avg_entry * 1.10

        if ltp >= sl_level:
            logger.warning(f"RISK TRIGGER: LTP {ltp} >= SL {sl_level:.2f}")
            target_order = (
                list(desk.active_sl_orders.values())[0] if desk.active_sl_orders else "UNKNOWN"
            )
            return {
                "event": "feed_update",
                "trigger": "SL_BREACH",
                "action": "EXIT_POSITION",
                "ltp": ltp,
                "sl_level": round(sl_level, 2),
                "command": "EXIT",
                "reason": f"SL breach: LTP {ltp} >= {sl_level:.2f}",
            }

        if desk.tsl_active and ltp > desk.tsl_level:
            logger.warning(f"RISK TRIGGER: TSL breach LTP {ltp} > TSL {desk.tsl_level:.2f}")
            target_order = (
                list(desk.active_sl_orders.values())[0] if desk.active_sl_orders else "UNKNOWN"
            )
            return {
                "event": "feed_update",
                "trigger": "TSL_BREACH",
                "action": "MODIFY_SL",
                "ltp": ltp,
                "tsl_level": round(desk.tsl_level, 2),
                "target_order": target_order,
                "command": "MODIFY",
                "new_trigger": round(ltp + 25, 2),
            }

        logger.debug(f"Feed tick: token={token} ltp={ltp} — no trigger")
        return {"event": "feed_update", "action": "HOLD", "ltp": ltp}

    @staticmethod
    def on_risk_command(command: Dict) -> dict:
        cmd = command.get("command", "UNKNOWN")
        order_id = command.get("order_id", "")
        reason = command.get("reason", "")

        if cmd == "MODIFY":
            new_price = command.get("new_trigger", 0.0)
            logger.info(f"[PAPER] EXECUTIONER: MODIFY order {order_id} → trigger={new_price}")
            return {
                "flow": "Executioner → Risk Agent",
                "action": "MODIFY_CONFIRMED",
                "order_id": order_id,
                "new_trigger": new_price,
                "status": "SUCCESS",
                "mode": "PAPER",
            }

        if cmd == "CANCEL":
            logger.info(f"[PAPER] EXECUTIONER: CANCEL order {order_id} ({reason})")
            return {
                "flow": "Executioner → Risk Agent",
                "action": "CANCEL_CONFIRMED",
                "order_id": order_id,
                "reason": reason,
                "status": "SUCCESS",
                "mode": "PAPER",
            }

        if cmd == "EXIT":
            logger.info(f"[PAPER] EXECUTIONER: EXIT all positions ({reason})")
            desk.positions_open = False
            desk.transition(DeskPhase.CLOSED)
            return {
                "flow": "Executioner → Risk Agent",
                "action": "EXIT_CONFIRMED",
                "reason": reason,
                "status": "SUCCESS",
                "mode": "PAPER",
            }

        return {"error": f"Unknown command: {cmd}"}
