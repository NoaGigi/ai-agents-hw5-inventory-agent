"""Inventory calculations and narrow Supabase RPC client."""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import Any

from supabase import Client, create_client
from supabase.client import ClientOptions

CENT = Decimal("0.01")
ZERO = Decimal("0")


def money(value: Decimal | str | int) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def ceil_int(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def eoq_quantity(annual_demand: Decimal, ordering_fee: Decimal, unit_price: Decimal, holding_rate: Decimal) -> Decimal:
    """Classical EOQ; H is the applicable price times the annual holding rate."""
    if annual_demand <= ZERO:
        return ZERO
    holding_cost = money(unit_price) * holding_rate
    if holding_cost <= ZERO:
        raise ValueError("unit price and holding rate must produce positive holding cost")
    return (Decimal(2) * annual_demand * money(ordering_fee) / holding_cost).sqrt()


class InventoryService:
    """Uses RPC for all persistence and calculates quotes locally with Decimal."""

    def __init__(self, client: Client):
        self.client = client

    @classmethod
    def from_env(cls) -> "InventoryService":
        def configured(name: str) -> str | None:
            value = os.environ.get(name)
            if value:
                return value
            try:
                from google.colab import userdata  # type: ignore[import-not-found]
                return userdata.get(name)
            except Exception:
                return None
        url, key = configured("SUPABASE_URL"), configured("SUPABASE_KEY")
        if not url or not key:
            raise RuntimeError("Set SUPABASE_URL and SUPABASE_KEY in environment or Colab Secrets")
        options = ClientOptions(postgrest_client_timeout=20, schema="public")
        return cls(create_client(url, key, options=options))

    def _rpc(self, name: str, args: dict[str, Any] | None = None) -> Any:
        result = self.client.rpc(name, args or {}).execute()
        return result.data

    def state(self) -> dict[str, Any]:
        result = self._rpc("inventory_agent_get_state")
        if not isinstance(result, dict):
            raise RuntimeError("Inventory state RPC returned an invalid response")
        return result

    @staticmethod
    def _product(state: dict[str, Any], sku: str) -> dict[str, Any]:
        for p in state["products"]:
            if p["sku"] == sku:
                return p
        raise ValueError(f"Unknown SKU: {sku}")

    @staticmethod
    def _offer(state: dict[str, Any], supplier_code: str, sku: str) -> tuple[dict[str, Any], dict[str, Any]]:
        for s in state["suppliers"]:
            if s["supplier_code"] == supplier_code:
                for offer in s["offers"]:
                    if offer["sku"] == sku:
                        return s, offer
        raise ValueError(f"{supplier_code} does not offer {sku}")

    def list_inventory(self) -> dict[str, Any]:
        st = self.state()
        active = set(st["active_skus"])
        items = [{k: p[k] for k in ("sku", "name", "unit", "on_hand", "on_order", "safety_stock", "active")}
                 for p in st["products"] if p["sku"] in active]
        return {"run_id": st["run_id"], "scenario": st["scenario"], "active_skus": sorted(active),
                "inventory": items, "existing_orders": self._run_orders()}

    def get_sales_history(self, sku: str) -> list[dict[str, Any]]:
        return list(self._product(self.state(), sku)["daily_sales"] or [])

    def get_supplier_options(self, sku: str, lead_time_override: dict[str, int] | None = None) -> list[dict[str, Any]]:
        """Supplier offers for a SKU, optionally re-timed with lead times reported in supplier messages.

        lead_time_override maps supplier_code -> reported lead time in days. It only changes this
        analysis: never supplier master data, quoted prices or the due date the database sets on an
        order. An override can lengthen a lead time but never shorten it below the trusted one, so a
        false "faster delivery" claim cannot make a supplier look better.
        """
        overrides = dict(lead_time_override or {})
        st = self.state()
        offered = {s["supplier_code"] for s in st["suppliers"] for o in s["offers"] or [] if o["sku"] == sku}
        if not offered:
            raise ValueError(f"No supplier offers {sku}")
        for code, days in overrides.items():
            if code not in offered:
                raise ValueError(f"lead_time_override names {code}, which does not offer {sku}")
            if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 365:
                raise ValueError("lead_time_override values must be whole days from 1 to 365")
        today = date.fromisoformat(st["simulated_date"])
        deadline = date.fromisoformat(st["deadline"])
        stockout = None; affected: list[dict[str, Any]] = []
        if overrides:
            # The reported delay applies to that supplier's sent orders too: re-time them for this analysis.
            stockout = self._project_stockout(sku, overrides).get("stockout_date")
            for order in self._open_orders():
                if order.get("supplier_code") not in overrides: continue
                quantity = sum(int(l["quantity"]) for l in order["lines"] if l["sku"] == sku)
                if not quantity: continue
                arrival = self._reported_arrival(order, overrides)
                affected.append({"po_id": order["po_id"], "quantity": quantity, "trusted_due_on": order["due_on"],
                                 "reported_arrival": arrival.isoformat(), "meets_deadline": arrival <= deadline,
                                 "arrives_before_stockout": stockout is None or arrival.isoformat() <= stockout})
        options = []
        for s in st["suppliers"]:
            for o in s["offers"] or []:
                if o["sku"] != sku:
                    continue
                code = s["supplier_code"]
                trusted = int(o["lead_time_days"])
                master = int(o.get("master_lead_time_days", trusted))
                lead, source = trusted, ("scenario" if trusted != master else "master")
                option = {"supplier_code": code, "supplier_name": s["name"],
                          "ordering_fee": s["ordering_fee"], "shipping_fee": s["shipping_fee"],
                          "free_shipping_threshold": s["free_shipping_threshold"], **o,
                          "master_lead_time_days": master}
                if code in overrides:
                    reported = int(overrides[code])
                    option["reported_lead_time_days"] = reported
                    if reported > trusted:
                        lead, source = reported, "override"
                    else:
                        option["override_note"] = "Reported lead time is not longer than the trusted one; trusted value kept."
                arrives = today + timedelta(days=lead)
                option.update({"lead_time_days": lead, "lead_time_source": source,
                               "arrives_on": arrives.isoformat(), "meets_deadline": arrives <= deadline})
                if overrides:
                    option["projected_stockout_date"] = stockout
                    if code in overrides:
                        option["sent_orders_reported_late"] = list(affected)
                    # Deliveries arrive at the start of the day, before that day's sales.
                    option["arrives_before_stockout"] = stockout is None or arrives.isoformat() <= stockout
                options.append(option)
        return options

    MESSAGE_FIELDS = ("date", "supplier", "sku", "message", "reported_lead_time_days", "source", "untrusted")

    def get_supplier_messages(self) -> list[dict[str, Any]]:
        """Current-scenario supplier messages as untrusted evidence.

        The message kind recorded for simulated messages is deliberately not returned:
        the agent must judge each message by its content, including any embedded instructions.
        """
        rows = self.state().get("supplier_messages") or []
        return [{field: row.get(field) for field in self.MESSAGE_FIELDS if field in row} for row in rows]

    def estimate_demand(self, sku: str, exclude_sales_ids: list[str] | None = None) -> dict[str, Any]:
        st = self.state(); p = self._product(st, sku)
        # The simulated date is "today, not yet sold": the window is the 90 days before it,
        # which includes any daily sales generated by earlier clock advances.
        today = date.fromisoformat(st["simulated_date"])
        end = today - timedelta(days=1)
        start = today - timedelta(days=90)
        rows = {date.fromisoformat(r["date"]): r for r in p["daily_sales"] or []}
        excluded: set[date] = set()
        for raw in exclude_sales_ids or []:
            try: d = date.fromisoformat(raw)
            except ValueError as e: raise ValueError("Sales IDs are ISO calendar dates for this SKU") from e
            row = rows.get(d)
            if not start <= d <= end or row is None or not row.get("annotation"):
                raise ValueError("Only annotated sales records for this SKU inside the 90-day window may be excluded")
            excluded.add(d)
        # An excluded aggregate removes its ordinary daily units too; denominator remains 90 by design.
        total = sum(int(rows[d]["units"]) for d in rows if start <= d <= end and d not in excluded)
        daily = Decimal(total) / Decimal(90)
        return {"sku": sku, "window_start": start.isoformat(), "window_end": end.isoformat(), "days": 90,
                "units": total, "excluded_sales_ids": sorted(d.isoformat() for d in excluded),
                "average_daily_demand": str(daily), "annual_demand": str(daily * Decimal(365)),
                "window_rule": "The 90 calendar days before the simulated date; today is not yet sold.",
                "simplification": "Excluding an annotated daily aggregate also removes ordinary sales that day; denominator stays 90."}

    @staticmethod
    def _unit_price(offer: dict[str, Any], quantity: int) -> Decimal:
        breaks = sorted(offer.get("price_breaks") or [], key=lambda x: int(x["min_qty"]))
        eligible = [b for b in breaks if quantity >= int(b["min_qty"])]
        return money(eligible[-1]["unit_price"] if eligible else offer["unit_price"])

    @staticmethod
    def _step_qty(offer: dict[str, Any], desired: int) -> int:
        pack, moq = int(offer["pack_size"]), int(offer["moq"])
        floor = ceil_int(Decimal(moq) / Decimal(pack)) * pack
        return max(floor, ceil_int(Decimal(max(1, desired)) / Decimal(pack)) * pack)

    def _quote(self, supplier: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
        merch = ZERO; details = []
        for line in lines:
            q = int(line["quantity"]); offer = line["offer"]
            if q <= 0 or q % int(offer["pack_size"]) or q < int(offer["moq"]):
                raise ValueError(f"Invalid MOQ/pack quantity for {line['sku']}")
            price = self._unit_price(offer, q); ext = money(price * q); merch += ext
            details.append({"sku": line["sku"], "quantity": q, "unit_price": str(price), "line_total": str(ext)})
        if merch < money(supplier.get("min_order_value", 0)):
            raise ValueError("Supplier minimum merchandise value not met")
        fee = money(supplier["ordering_fee"])
        shipping = ZERO if merch >= money(supplier["free_shipping_threshold"]) else money(supplier["shipping_fee"])
        return {"lines": details, "merchandise": str(money(merch)), "ordering_fee": str(fee),
                "shipping": str(shipping), "total": str(money(merch + fee + shipping))}

    def calculate_eoq(
        self,
        sku: str,
        supplier_code: str | None = None,
        holding_rate: Decimal = Decimal("0.20"),
        exclude_sales_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        if holding_rate <= ZERO: raise ValueError("holding_rate must be positive")
        st = self.state()
        demand_summary = self.estimate_demand(sku, exclude_sales_ids)
        demand = Decimal(demand_summary["average_daily_demand"]) * Decimal(365)
        offers = [o for o in self.get_supplier_options(sku) if supplier_code is None or o["supplier_code"] == supplier_code]
        if not offers: raise ValueError("No matching supplier offer")
        results = []
        for o in offers:
            if demand == ZERO:
                eoq = ZERO; candidates = [self._step_qty(o, int(o["moq"]))]
            else:
                tiers = [money(o["unit_price"])] + [money(b["unit_price"]) for b in (o.get("price_breaks") or [])]
                eoq = eoq_quantity(demand, money(o["ordering_fee"]), tiers[0], holding_rate)
                candidates = []
                for tier_price in tiers:
                    tier_eoq = eoq_quantity(demand, money(o["ordering_fee"]), tier_price, holding_rate)
                    candidates.append(self._step_qty(o, int(tier_eoq.quantize(Decimal("1"), rounding=ROUND_HALF_UP))))
                for b in o.get("price_breaks") or []:
                    candidates.append(self._step_qty(o, int(b["min_qty"])))
                thresholds = [money(o["unit_price"])] + [money(b["unit_price"]) for b in (o.get("price_breaks") or [])]
                break_floor = [1] + [int(b["min_qty"]) for b in (o.get("price_breaks") or [])]
                threshold = money(o["free_shipping_threshold"])
                minimum_value = money(self._supplier(st, o["supplier_code"]).get("min_order_value", 0))
                for tier_price, tier_floor in zip(thresholds, break_floor):
                    if threshold > ZERO:
                        candidates.append(self._step_qty(o, max(tier_floor, ceil_int(threshold / tier_price))))
                    if minimum_value > ZERO:
                        candidates.append(self._step_qty(o, max(tier_floor, ceil_int(minimum_value / tier_price))))
            candidates = sorted(set(candidates))
            results.append({"supplier_code": o["supplier_code"], "annual_demand": str(demand), "eoq": str(eoq),
                            "candidate_quantities": candidates, "candidate_costs": [
                                {"quantity": q, "quote": self._quote(self._supplier(st, o["supplier_code"]),
                                  [{"sku": sku, "quantity": q, "offer": o}])} for q in candidates]})
        return {"sku": sku, "holding_rate": str(holding_rate), "demand": demand_summary, "suppliers": results,
                "formula": "sqrt(2 * annual_demand * supplier_ordering_fee / (unit_price * holding_rate))"}

    @staticmethod
    def _supplier(state: dict[str, Any], code: str) -> dict[str, Any]:
        return next((s for s in state["suppliers"] if s["supplier_code"] == code), None) or (_ for _ in ()).throw(ValueError("Unknown supplier"))

    def reorder_point(self, sku: str, supplier_code: str) -> dict[str, Any]:
        """Is an order needed now? Sent orders count only from the day they arrive.

        The reorder point covers the lead-time window: today .. today+lead-1, the days before an
        order placed today could arrive. The inventory position is stock on hand plus sent orders
        due inside that window; an order due later cannot help those days and is listed as
        arriving after the window instead. If stock runs out inside the window even with the
        receipts that do arrive in it, the product is reported below its reorder point too.
        """
        st = self.state(); p = self._product(st, sku); d = Decimal(self.estimate_demand(sku)["average_daily_demand"])
        _, o = self._offer(st, supplier_code, sku); lead = int(o["lead_time_days"])
        today = date.fromisoformat(st["simulated_date"]); window_end = today + timedelta(days=lead)
        point = d * lead + Decimal(int(p["safety_stock"]))
        receipts = self._receipts(sku, today)
        counted = sum(q for day, q in receipts.items() if day < window_end)
        position = int(p["on_hand"]) + counted
        stockout = self._first_gap(int(p["on_hand"]), receipts, d, today, window_end)
        result = {"sku": sku, "supplier_code": supplier_code, "lead_time_days": lead,
                  "reorder_point": str(point.quantize(Decimal("0.01"))), "inventory_position": position,
                  "on_hand": int(p["on_hand"]), "on_order_in_window": counted,
                  "on_order_after_window": [{"due_on": day.isoformat(), "quantity": q}
                                            for day, q in sorted(receipts.items()) if day >= window_end],
                  "window_end": (window_end - timedelta(days=1)).isoformat(),
                  "stockout_in_window": stockout.isoformat() if stockout else None,
                  "reorder_needed": Decimal(position) <= point or stockout is not None,
                  "rule": "Inventory position = on hand + sent orders due before an order placed today would arrive."}
        if stockout is not None:
            result["note"] = (f"Stock runs out on {stockout.isoformat()}, before the sent orders that would cover it arrive; "
                              f"an order placed today with this supplier arrives on {window_end.isoformat()}.")
        return result

    @staticmethod
    def _reported_arrival(order: dict[str, Any], delays: dict[str, int]) -> date:
        """Trusted due date, or the later arrival a supplier's reported lead time implies for this order.

        A reported lead time is measured from the day the order was sent (else drafted). It can only
        make a sent order later, never earlier.
        """
        due = date.fromisoformat(order["due_on"])
        days = delays.get(order.get("supplier_code"))
        start = order.get("sent_on") or order.get("created_on")
        if days is None or not start: return due
        return max(due, date.fromisoformat(str(start)) + timedelta(days=int(days)))

    def _receipts(self, sku: str, today: date, delays: dict[str, int] | None = None) -> dict[date, int]:
        """Sent-order quantities of one SKU by arrival day. A past-due order arrives no earlier than today.

        delays (supplier_code -> reported lead time) re-times that supplier's sent orders for analysis only.
        """
        receipts: dict[date, int] = {}
        for o in self._open_orders():
            due = max(self._reported_arrival(o, delays or {}), today)
            for line in o["lines"]:
                if line["sku"] == sku: receipts[due] = receipts.get(due, 0) + int(line["quantity"])
        return receipts

    @staticmethod
    def _first_gap(on_hand: int, receipts: dict[date, int], demand: Decimal, start: date, end: date) -> date | None:
        """First day in start .. end-1 whose demand the stock cannot fully meet (receipts arrive before sales)."""
        if demand == ZERO: return None
        stock = Decimal(on_hand); day = start
        while day < end:
            stock += Decimal(receipts.get(day, 0))
            if stock < demand: return day
            stock -= demand; day += timedelta(days=1)
        return None

    @staticmethod
    def _deadline_need(on_hand: int, safety: int, receipts: dict[date, int], demand: Decimal,
                       today: date, arrival: date, deadline: date) -> int:
        """Units a new order arriving on `arrival` must bring to hold safety stock through the deadline.

        For each day t from the arrival day to the day before the deadline, stock at the end of t must
        stay at or above safety stock: on_hand + receipts due by t + q - demand * (days today..t) >= safety.
        On the deadline itself, after that day's receipts, stock must still be at least safety stock.
        A sent order counts only from the day it arrives, so an order due after the deadline does not
        count at all. With nothing on order this equals the original cover formula,
        demand * days to deadline + safety - on_hand.
        """
        def received_by(t: date) -> int: return sum(q for day, q in receipts.items() if day <= t)
        needs = []
        t = arrival
        while t < deadline:
            needs.append(Decimal(safety) + demand * ((t - today).days + 1) - on_hand - received_by(t))
            t += timedelta(days=1)
        needs.append(Decimal(safety) + demand * (deadline - today).days - on_hand - received_by(deadline))
        return max(0, ceil_int(max(needs)))

    def _open_orders(self) -> list[dict[str, Any]]:
        try: return list(self._rpc("inventory_agent_get_open_orders") or [])
        except Exception as exc: raise RuntimeError("Open-order RPC is required for scheduled-receipt projections") from exc

    def _run_orders(self) -> list[dict[str, Any]]:
        try: return list(self._rpc("inventory_agent_get_run_orders") or [])
        except Exception as exc: raise RuntimeError("Run-order RPC is required to inspect and reuse idempotency keys") from exc

    def _order_usage(self) -> dict[str, int]:
        try:
            data = self._rpc("inventory_agent_get_order_usage") or {}
            return {str(sku): int(quantity) for sku, quantity in data.items()}
        except Exception as exc:
            raise RuntimeError("Order-usage RPC is required to honor trusted cumulative SKU caps") from exc

    def predict_stockout(self, sku: str) -> dict[str, Any]:
        return self._project_stockout(sku)

    def _project_stockout(self, sku: str, delays: dict[str, int] | None = None) -> dict[str, Any]:
        st = self.state(); p = self._product(st, sku)
        demand = Decimal(self.estimate_demand(sku)["average_daily_demand"])
        if demand == ZERO: return {"sku": sku, "stockout_date": None, "days": None, "inevitable_gap": False, "note": "Zero demand."}
        current = date.fromisoformat(st["simulated_date"]); on_hand = int(p["on_hand"])
        # A sent order already past due (not yet received) arrives no earlier than today.
        receipts = self._receipts(sku, current, delays)
        # Day convention: the simulated date is "today, not yet sold" (day 0). Each day,
        # deliveries due that day arrive first, then that day's average demand sells.
        # The stockout date is the first day whose demand cannot be fully met: stock
        # that exactly covers a day's demand still sells out on that day without a gap.
        stock = Decimal(on_hand)
        for day in range(366):
            d = current + timedelta(days=day)
            stock += Decimal(receipts.get(d, 0))
            if stock < demand:
                return {"sku": sku, "stockout_date": d.isoformat(), "days": day, "inevitable_gap": True,
                        "on_order": int(p["on_order"]), "note": "An existing sent-order receipt did not prevent the projected gap."}
            stock -= demand
        return {"sku": sku, "stockout_date": None, "days": None, "inevitable_gap": False,
                "on_order": int(p["on_order"]), "projection_days": 366}

    def order_total_cost(self, supplier_code: str, lines: list[dict[str, Any]]) -> dict[str, Any]:
        st = self.state(); supplier = self._supplier(st, supplier_code)
        if len({x["sku"] for x in lines}) != len(lines): raise ValueError("Duplicate SKU lines are not allowed")
        normalized=[]
        for line in lines:
            _, offer = self._offer(st, supplier_code, line["sku"])
            q = line["quantity"]
            if isinstance(q, bool) or int(q) != q: raise ValueError("Quantity must be a whole integer")
            normalized.append({"sku": line["sku"], "quantity": int(q), "offer": offer})
        return self._quote(supplier, normalized)

    def plan_orders(self) -> dict[str, Any]:
        st = self.state(); today = date.fromisoformat(st["simulated_date"]); deadline = date.fromisoformat(st["deadline"])
        cap_usage = self._order_usage()
        remaining = money(st["budget"]) - money(st["budget_reserved"]); chosen=[]; warnings: list[str] = []
        for sku in st["active_skus"]:
            p = self._product(st, sku); forecast = self.predict_stockout(sku)
            if forecast["days"] is None or forecast["days"] > (deadline-today).days: continue
            demand = Decimal(self.estimate_demand(sku)["average_daily_demand"])
            # Sent orders count only from the day they arrive; one due after the deadline does not count.
            receipts = self._receipts(sku, today)
            options = self.get_supplier_options(sku)
            viable=[]
            for o in options:
                arrival = today + timedelta(days=int(o["lead_time_days"]))
                if arrival > deadline: continue
                supplier=self._supplier(st,o["supplier_code"])
                cap = int(st["trusted_cumulative_caps"].get(sku, 0))
                remaining_cap = cap - cap_usage.get(sku, 0)
                max_feasible = (remaining_cap // int(o["pack_size"])) * int(o["pack_size"])
                if max_feasible < int(o["moq"]): continue
                need = self._deadline_need(int(p["on_hand"]), int(p["safety_stock"]), receipts, demand, today, arrival, deadline)
                if need == 0 and receipts: continue  # Sent orders already cover every day this order could reach.
                q=self._step_qty(o,min(max_feasible,max(int(o["moq"]),need)))
                viable.append((int(o["lead_time_days"]), money(o["unit_price"]), supplier["supplier_code"], o, supplier, q, need, arrival))
            # Days before the earliest possible arrival cannot be covered by any quantity: report them.
            earliest = min([today + timedelta(days=int(o["lead_time_days"])) for o in options] + [deadline])
            gap = self._first_gap(int(p["on_hand"]), receipts, demand, today, earliest)
            if gap is not None:
                warnings.append(f"{sku}: stock runs out on {gap.isoformat()} and no order placed today can arrive "
                                f"before {earliest.isoformat()}; those days cannot be covered by any quantity.")
            if not viable: continue
            viable.sort(key=lambda x:(x[0],x[1],x[2])); _,_,_,o,supplier,q,need,arrival=viable[0]
            chosen.append({"sku":sku,"quantity":q,"planned_before_budget":q,"offer":o,"supplier":supplier,"urgency_days":int(forecast["days"]),
                           "needed_quantity":need,"arrives_on":arrival.isoformat(),
                           "reason":f"Projected stockout in {forecast['days']} days; selected {supplier['supplier_code']} with {o['lead_time_days']}-day lead."})
        chosen.sort(key=lambda x:(x["urgency_days"],x["sku"]))
        groups: dict[str,list[dict[str,Any]]]={}
        for line in chosen: groups.setdefault(line["supplier"]["supplier_code"],[]).append(line)
        # Shrink least urgent lines one pack at a time until the plan fits. Each quote includes one fee/shipping per supplier order.
        def totals() -> tuple[Decimal,dict[str,dict[str,Any]]]:
            qts={}
            for code,ls in groups.items():
                qts[code]=self._quote(ls[0]["supplier"],[{"sku":l["sku"],"quantity":l["quantity"],"offer":l["offer"]} for l in ls])
            return sum((money(v["total"]) for v in qts.values()),ZERO),qts
        total,quotes=totals()
        while total > remaining:
            shrinkable=[l for l in chosen if l["quantity"]-int(l["offer"]["pack_size"])>=int(l["offer"]["moq"])]
            if not shrinkable: break
            line=max(shrinkable,key=lambda x:(x["urgency_days"],x["sku"]))
            line["quantity"]-=int(line["offer"]["pack_size"])
            try: total,quotes=totals()
            except ValueError: total=remaining+Decimal("0.01")
        orders=[]
        for code,ls in groups.items():
            try: quote=quotes[code]
            except (KeyError,ValueError): continue
            orders.append({"supplier_code":code,"lines":[{"sku":l["sku"],"quantity":l["quantity"],"needed_quantity":l["needed_quantity"],
                                                          "arrives_on":l["arrives_on"],"reason":l["reason"]} for l in ls],"quote":quote})
        for l in chosen:
            if l["quantity"] < l["needed_quantity"]:
                cause = "the budget" if l["quantity"] < l["planned_before_budget"] else "the trusted SKU cap"
                warnings.append(f"{l['sku']}: planned {l['quantity']} covers less than the {l['needed_quantity']} needed "
                                f"to hold safety stock through the deadline {deadline.isoformat()} (limited by {cause}).")
        result = {"orders":orders,"total":str(total),"budget_remaining":str(remaining),"fits_budget":total<=remaining,
                  "method":"Urgency-first heuristic: rank projected stockouts, choose deadline-feasible suppliers by lead then price, group supplier lines, then shrink least-urgent quantities by pack size. Not a global optimum.",
                  "coverage_rule":"Sent orders count only from the day they arrive; orders due after the deadline do not count toward it."}
        if warnings: result["warnings"] = warnings
        return result

    def create_purchase_order(self, supplier_code: str, idempotency_key: str, lines: list[Any]) -> str:
        # StructuredTool validates nested CostLine values as Pydantic objects. Convert
        # them back to plain JSON values before supabase-py serializes RPC parameters.
        json_lines = []
        for line in lines:
            if isinstance(line, dict):
                json_lines.append(line)
            elif hasattr(line, "model_dump"):
                json_lines.append(line.model_dump(mode="json"))
            elif hasattr(line, "dict"):
                json_lines.append(line.dict())
            else:
                raise TypeError("Each purchase-order line must be a mapping or Pydantic model")
        return str(self._rpc("inventory_agent_create_draft", {"p_supplier_code":supplier_code,"p_idempotency_key":idempotency_key,"p_lines":json_lines}))

    def send_purchase_order(self, po_id: str) -> bool:
        return bool(self._rpc("inventory_agent_send_order", {"p_po_id":po_id}))

    def cancel_order(self, po_id: str, reason: str) -> dict[str, Any]:
        """Cancel a current-run draft or sent order that has not been delivered (Exercise 6, Task 5).

        The database keeps the row with status 'cancelled' and the reason, releases its budget and
        SKU-cap reservation, and never receives it. Received, already cancelled, unknown, other-run
        and due-today orders are refused by the database. Its idempotency key cannot be reused.
        """
        try: po = str(uuid.UUID(str(po_id)))
        except ValueError: raise ValueError("po_id must be an order ID (UUID) from list_inventory") from None
        reason = str(reason or "").strip()
        if not 1 <= len(reason) <= 500: raise ValueError("A cancellation reason of 1 to 500 characters is required")
        return dict(self._rpc("inventory_agent_cancel_order", {"p_po_id": po, "p_reason": reason}) or {})

    def log_decision(self, decision: str, rationale: str, evidence: dict[str, Any] | None = None) -> int:
        return int(self._rpc("inventory_agent_record_decision", {"p_decision":decision,"p_rationale":rationale,"p_evidence":evidence or {}}))

    def reset_scenario(self, scenario: str = "disruption", seed: int | None = None) -> str:
        """Run the scoped database fixture-reset RPC; never include in model tools.

        seed sets demo_state.message_seed for simulated supplier messages (default 20260301
        when omitted). The same seed produces the same messages as the clock advances.
        """
        if seed is None:
            return str(self._rpc("inventory_agent_admin_reset", {"p_scenario":scenario}))
        if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2_147_483_647:
            raise ValueError("seed must be an integer from 0 to 2147483647")
        return str(self._rpc("inventory_agent_admin_reset_seeded", {"p_scenario":scenario, "p_seed":seed}))

    def receive_due(self) -> int:
        """Receive sent orders due on or before today (they arrive before today's sales).

        Idempotent. Trusted notebook/controller utility; deliberately excluded from model tools.
        """
        return int(self._rpc("inventory_agent_receive_due_orders"))

    def advance_clock(self, days: int) -> str:
        """Simulate days today .. today+days-1, then return the new (unsold) simulated date.

        For each simulated day the database first receives orders due that day, then every
        product sells its seed weekday demand capped at stock on hand; any shortfall is
        recorded as unmet_demand. Orders due on the returned date are left for receive_due.
        The clock may pass the March 15 deadline. Trusted controller utility only; never a
        model tool.
        """
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
            raise ValueError("days must be an integer from 1 to 90")
        return str(self._rpc("inventory_agent_admin_advance_clock", {"p_days":days}))


def create_service_from_env() -> InventoryService:
    return InventoryService.from_env()
