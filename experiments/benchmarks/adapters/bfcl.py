"""BFCL-style Function Calling & Multi-Turn benchmark adapter (Phase 2).

Dynamically builds real Pydantic-validated ``BaseTool`` instances from task
definitions, supports deterministic stateless and stateful mock handlers, and
records every invoked call for exact evaluation.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable, ClassVar

from pydantic import BaseModel, Field, create_model

from experiments.benchmarks.adapters.base import BaseBenchmarkAdapter, TaskEnvironment
from experiments.benchmarks.models import BenchmarkTask
from harness.exceptions import ToolExecutionError
from harness.tools.base import BaseTool
from harness.tools.registry import ToolRegistry

_TYPE_MAP: dict[str, type[Any]] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}


def _make_args_model(tool_name: str, params_spec: dict[str, dict[str, Any]]) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for param_name, spec in params_spec.items():
        py_type = _TYPE_MAP.get(spec.get("type", "string"), Any)
        description = spec.get("description", "")
        if spec.get("required", False):
            fields[param_name] = (py_type, Field(..., description=description))
        else:
            default = spec.get("default", None)
            fields[param_name] = (py_type | None, Field(default=default, description=description))
    model_name = "".join(part.capitalize() for part in tool_name.split("_")) + "Args"
    return create_model(model_name, **fields)


def _execute_handler(handler_name: str, args: dict[str, Any], store: dict[str, Any]) -> dict[str, Any]:
    if handler_name == "compound_interest":
        p = float(args["principal"])
        r = float(args["annual_rate"])
        n = int(args["compounds_per_year"])
        t = int(args["years"])
        balance = round(p * ((1.0 + r / n) ** (n * t)), 2)
        return {"final_balance": balance, "principal": p, "years": t}

    if handler_name == "weather":
        city = str(args["city"]).strip()
        unit = str(args.get("unit") or "celsius").strip().lower()
        base_c = {"tokyo": 22.0, "london": 15.0, "san francisco": 18.0, "new york": 20.0}
        temp_c = base_c.get(city.lower(), 20.0)
        temp = round(temp_c * 9.0 / 5.0 + 32.0, 1) if unit == "fahrenheit" else temp_c
        return {"city": city, "unit": unit, "temperature": temp, "condition": "partly cloudy"}

    if handler_name == "convert_currency":
        amount = float(args["amount"])
        src = str(args["from_currency"]).upper()
        dst = str(args["to_currency"]).upper()
        rates_to_usd = {"USD": 1.0, "EUR": 1.0869565, "JPY": 0.0067, "GBP": 1.27}
        if src == "USD" and dst == "EUR":
            converted = round(amount * 0.92, 2)
        elif src in rates_to_usd and dst in rates_to_usd:
            usd = amount * rates_to_usd[src]
            converted = round(usd / rates_to_usd[dst], 2)
        else:
            raise ToolExecutionError(f"Unsupported currency pair: {src}->{dst}")
        return {"from": src, "to": dst, "amount": amount, "converted_amount": converted}

    if handler_name == "shipping":
        weight = float(args["weight_kg"])
        zone = str(args["zone"]).upper()
        zone_base = {"US": 8.0, "EU": 20.0, "APAC": 25.0}
        if zone not in zone_base:
            raise ToolExecutionError(f"Unknown shipping zone: {zone}")
        cost = round(zone_base[zone] + weight * 6.0, 2)
        return {"zone": zone, "weight_kg": weight, "cost_usd": cost}

    if handler_name == "search_flights":
        origin = str(args["origin"]).upper()
        dest = str(args["destination"]).upper()
        date = str(args["date"])
        return {
            "origin": origin,
            "destination": dest,
            "date": date,
            "flights": [{"flight_no": "NH007", "price_usd": 850}],
        }

    if handler_name == "check_hotel":
        city = str(args["city"])
        nights = int(args["nights"])
        nightly = 180
        return {"city": city, "nights": nights, "nightly_rate_usd": nightly, "total_usd": nightly * nights}

    if handler_name == "stock_price":
        ticker = str(args["ticker"]).upper()
        prices = {"AAPL": 220.0, "MSFT": 430.0, "GOOG": 185.0}
        if ticker not in prices:
            raise ToolExecutionError(f"Unknown stock ticker: {ticker}")
        return {"ticker": ticker, "price_usd": prices[ticker]}

    # Stateful multi-turn handlers
    if handler_name == "create_ticket":
        tickets = store.setdefault("tickets", {})
        ticket_id = f"TKT-{101 + len(tickets)}"
        tickets[ticket_id] = {
            "ticket_id": ticket_id,
            "title": args["title"],
            "priority": args["priority"],
            "notes": [],
        }
        return tickets[ticket_id]

    if handler_name == "update_ticket":
        tickets = store.setdefault("tickets", {})
        tid = args["ticket_id"]
        if tid not in tickets:
            raise ToolExecutionError(f"Ticket '{tid}' not found.")
        if args.get("priority"):
            tickets[tid]["priority"] = args["priority"]
        if args.get("note"):
            tickets[tid]["notes"].append(args["note"])
        return tickets[tid]

    if handler_name == "get_ticket":
        tickets = store.setdefault("tickets", {})
        tid = args["ticket_id"]
        if tid not in tickets:
            raise ToolExecutionError(f"Ticket '{tid}' not found.")
        return tickets[tid]

    if handler_name == "create_order":
        orders = store.setdefault("orders", {})
        oid = f"ORD-{1 + len(orders)}"
        orders[oid] = {
            "order_id": oid,
            "customer": args["customer"],
            "items": [],
            "subtotal": 0.0,
            "discount_pct": 0.0,
            "total": 0.0,
        }
        return orders[oid]

    if handler_name == "add_order_item":
        orders = store.setdefault("orders", {})
        oid = args["order_id"]
        if oid not in orders:
            raise ToolExecutionError(f"Order '{oid}' not found.")
        item_total = round(int(args["quantity"]) * float(args["unit_price"]), 2)
        orders[oid]["items"].append(
            {
                "item_name": args["item_name"],
                "quantity": int(args["quantity"]),
                "unit_price": float(args["unit_price"]),
            }
        )
        orders[oid]["subtotal"] = round(orders[oid]["subtotal"] + item_total, 2)
        orders[oid]["total"] = round(orders[oid]["subtotal"] * (1.0 - orders[oid]["discount_pct"]), 2)
        return orders[oid]

    if handler_name == "apply_coupon":
        orders = store.setdefault("orders", {})
        oid = args["order_id"]
        if oid not in orders:
            raise ToolExecutionError(f"Order '{oid}' not found.")
        coupons = {"SAVE10": 0.10, "SAVE20": 0.20}
        code = str(args["coupon_code"]).upper()
        if code not in coupons:
            raise ToolExecutionError(f"Invalid coupon code: {code}")
        orders[oid]["discount_pct"] = coupons[code]
        orders[oid]["total"] = round(orders[oid]["subtotal"] * (1.0 - coupons[code]), 2)
        return orders[oid]

    if handler_name == "schedule_meeting":
        meetings = store.setdefault("meetings", {})
        mid = f"MTG-{1 + len(meetings)}"
        meetings[mid] = {
            "meeting_id": mid,
            "title": args["title"],
            "date": args["date"],
            "time": args["time"],
        }
        return meetings[mid]

    if handler_name == "reschedule_meeting":
        meetings = store.setdefault("meetings", {})
        mid = args["meeting_id"]
        if mid not in meetings:
            raise ToolExecutionError(f"Meeting '{mid}' not found.")
        meetings[mid]["date"] = args["date"]
        meetings[mid]["time"] = args["time"]
        return meetings[mid]

    if handler_name == "set_budget":
        budgets = store.setdefault("budgets", {})
        cat = str(args["category"])
        limit = float(args["limit"])
        budgets[cat] = {"category": cat, "limit": limit, "spent": 0.0, "remaining": limit, "expenses": []}
        return budgets[cat]

    if handler_name == "add_expense":
        budgets = store.setdefault("budgets", {})
        cat = str(args["category"])
        if cat not in budgets:
            raise ToolExecutionError(f"Budget category '{cat}' not initialized.")
        amt = float(args["amount"])
        budgets[cat]["expenses"].append({"amount": amt, "memo": args["memo"]})
        budgets[cat]["spent"] = round(budgets[cat]["spent"] + amt, 2)
        budgets[cat]["remaining"] = round(budgets[cat]["limit"] - budgets[cat]["spent"], 2)
        return budgets[cat]

    if handler_name == "get_budget_summary":
        budgets = store.setdefault("budgets", {})
        cat = str(args["category"])
        if cat not in budgets:
            raise ToolExecutionError(f"Budget category '{cat}' not found.")
        return budgets[cat]

    raise ToolExecutionError(f"Unknown mock handler: '{handler_name}'")


def _build_dynamic_tool(
    tool_spec: dict[str, Any],
    recorded_calls: list[dict[str, Any]],
    store: dict[str, Any],
) -> BaseTool:
    tool_name = str(tool_spec["name"])
    tool_desc = str(tool_spec.get("description") or "")
    handler_name = str(tool_spec["handler"])
    schema_cls = _make_args_model(tool_name, tool_spec.get("parameters") or {})

    class _DynamicBFCLTool(BaseTool):
        name: ClassVar[str] = tool_name
        description: ClassVar[str] = tool_desc
        args_schema: ClassVar[type[BaseModel]] = schema_cls

        async def execute(self, args: BaseModel) -> str:
            arg_dict = args.model_dump(exclude_none=True)
            recorded_calls.append({"name": tool_name, "arguments": arg_dict})
            payload = _execute_handler(handler_name, arg_dict, store)
            return json.dumps(payload, ensure_ascii=False)

    return _DynamicBFCLTool()


class BFCLAdapter(BaseBenchmarkAdapter):
    """Adapter for BFCL-style single-tool, irrelevance, multi-tool, and multi-turn tasks."""

    def prepare(self, task: BenchmarkTask, workspace: Path) -> TaskEnvironment:
        recorded_calls: list[dict[str, Any]] = []
        store: dict[str, Any] = copy.deepcopy(task.setup.get("initial_store") or {})
        registry = ToolRegistry()

        for tool_spec in task.setup.get("tools") or []:
            registry.register(_build_dynamic_tool(tool_spec, recorded_calls, store))

        return TaskEnvironment(
            workspace=workspace,
            registry=registry,
            state={"recorded_calls": recorded_calls, "store": store},
        )
