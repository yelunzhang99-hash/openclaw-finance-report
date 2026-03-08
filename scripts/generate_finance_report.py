from __future__ import annotations

import argparse
import html
import json
import re
import shutil
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

import pandas as pd

CATEGORIES = ["餐饮", "住房", "交通", "购物", "娱乐", "保险与金融", "医疗", "旅行", "收入", "未分类"]

LOCAL_KEYWORDS: Dict[str, List[str]] = {
    "餐饮": ["restaurant", "cafe", "lieferando", "mcdonald", "burger", "pizza", "yorma", "kfc", "studentenwerk"],
    "住房": ["miete", "rent", "nebenkosten", "strom", "gas", "wasser", "wohnung", "telekom"],
    "交通": ["db", "deutsche bahn", "uber", "taxi", "tankstelle", "shell", "aral", "bahn", "logpay"],
    "购物": ["amazon", "ikea", "media markt", "saturn", "dm", "rossmann", "rewe", "lidl", "aldi", "kaufland", "penny", "norma", "edeka", "tedi"],
    "娱乐": ["netflix", "spotify", "kino", "steam", "playstation", "xbox", "prime video", "lotto24"],
    "保险与金融": ["versicherung", "insurance", "kredit", "loan", "zins", "klarna", "paypal", "scalable", "broker"],
    "医疗": ["apotheke", "arzt", "krankenhaus", "medical", "krankenkasse", "techniker krankenkasse"],
    "旅行": ["hotel", "booking", "airbnb", "ryanair", "lufthansa"],
}

COMPANY_RULES: Dict[str, List[str]] = {
    "餐饮": ["mcdonald", "burger king", "kfc", "starbucks", "lieferando", "wolt", "subway"],
    "住房": ["deutsche wohnen", "vonovia", "telekom", "vodafone", "eon", "vattenfall", "stadtwerke"],
    "交通": ["deutsche bahn", "db", "uber", "bolt", "shell", "aral", "logpay", "flixbus"],
    "购物": [
        "amazon",
        "ebay",
        "ikea",
        "media markt",
        "saturn",
        "dm",
        "rossmann",
        "rewe",
        "lidl",
        "aldi",
        "kaufland",
        "edeka",
        "penny",
        "tedi",
    ],
    "娱乐": ["netflix", "spotify", "youtube", "steam", "playstation", "xbox", "disney+"],
    "保险与金融": ["paypal", "klarna", "scalable", "trade republic", "revolut", "allianz", "versicherung"],
    "医疗": ["apotheke", "techniker krankenkasse", "aok", "barmer", "arzt", "krankenhaus"],
    "旅行": ["booking.com", "airbnb", "ryanair", "lufthansa", "sixt", "eurowings"],
}


@dataclass
class SubscriptionCandidate:
    signature: str
    avg_amount: float
    months: int
    amount: float = 0.0
    payee: str = ""
    purpose: str = ""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OpenClaw Finance skill runner")
    parser.add_argument("--csv", nargs="*", default=[], help="One or more Sparkasse CSV files")
    parser.add_argument("--out-dir", default="skill_output", help="Output directory")
    parser.add_argument("--state-file", default="subscription_state.json", help="Subscription state JSON")
    parser.add_argument("--csv-store-dir", default="csv_data", help="Directory to persist monthly CSV files")
    parser.add_argument("--save-input-csv", dest="save_input_csv", action="store_true", default=True, help="Copy uploaded CSV into csv-store")
    parser.add_argument("--no-save-input-csv", dest="save_input_csv", action="store_false", help="Do not copy uploaded CSV into csv-store")
    parser.add_argument("--interactive", dest="interactive", action="store_true", default=True, help="Ask subscription survey questions in terminal")
    parser.add_argument("--no-interactive", dest="interactive", action="store_false", help="Disable terminal survey prompts")
    parser.add_argument("--web-lookup", dest="web_lookup", action="store_true", default=True, help="Enable online payee lookup")
    parser.add_argument("--no-web-lookup", dest="web_lookup", action="store_false", help="Disable online payee lookup")
    parser.add_argument("--reset-state", dest="reset_state", action="store_true", default=False, help="Reset server-side memory state before run")
    return parser.parse_args()


def collect_csv_inputs(csv_args: List[str], csv_store_dir: Path, save_input_csv: bool) -> List[Path]:
    csv_store_dir.mkdir(parents=True, exist_ok=True)
    if save_input_csv:
        for raw in csv_args:
            src = Path(raw)
            if not src.exists() or src.suffix.lower() != ".csv":
                continue
            month_name = infer_csv_month_name(src)
            target_name = f"{month_name}.csv" if month_name else src.name
            target = csv_store_dir / target_name
            if target.exists() and src.resolve() == target.resolve():
                continue
            shutil.copy2(src, target)

    stored = sorted([p for p in csv_store_dir.glob("*.csv") if p.is_file()], key=lambda x: x.name.lower())
    return stored


def load_csv(path: Path) -> pd.DataFrame:
    for enc in ("utf-8", "latin1", "cp1252"):
        try:
            return pd.read_csv(path, sep=";", quotechar='"', encoding=enc, dtype=str, keep_default_na=False)
        except Exception:
            pass
    return pd.read_csv(path, sep=None, engine="python", dtype=str)


def normalize_columns(df: pd.DataFrame) -> pd.DataFrame:
    required = {
        "date": ["Buchungstag", "Buchungsdatum", "Datum", "Date"],
        "amount": ["Betrag", "Amount", "Umsatz", "Wert"],
        "purpose": ["Verwendungszweck", "Buchungstext", "Buchungstext / Verwendungszweck"],
    }

    selected: Dict[str, str] = {}
    for key, candidates in required.items():
        for col in candidates:
            if col in df.columns:
                selected[key] = col
                break

    miss = [k for k in required if k not in selected]
    if miss:
        raise ValueError(f"Missing required columns {miss}. CSV columns: {list(df.columns)}")

    out = pd.DataFrame()
    out["date_raw"] = df[selected["date"]]
    out["amount_raw"] = df[selected["amount"]]
    out["purpose"] = df[selected["purpose"]].astype(str)
    payee_candidates = [
        "Beguenstigter/Zahlungspflichtiger",
        "Auftraggeber/Empfaenger",
        "Empfaenger",
        "Beguenstigter",
        "Name Zahlungsbeteiligter",
    ]
    payee_col = next((c for c in payee_candidates if c in df.columns), None)
    out["payee"] = df[payee_col].astype(str) if payee_col else ""

    for extra in ["Buchungstext", "Verwendungszweck"]:
        if extra in df.columns and extra != selected["purpose"]:
            out["purpose"] = out["purpose"].str.cat(df[extra].astype(str), sep=" | ")

    out["payee"] = out["payee"].str.replace(r"\s+", " ", regex=True).str.strip(" |")
    out["payee"] = out["payee"].apply(clean_purpose_text)
    out["purpose"] = out["purpose"].str.replace(r"\s+", " ", regex=True).str.strip(" |")
    out["purpose"] = out["purpose"].apply(clean_purpose_text)
    out.loc[out["payee"].eq(""), "payee"] = out["purpose"].apply(_extract_payee)
    return out


def clean_purpose_text(text: str) -> str:
    s = str(text)
    s = re.sub(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", " ", s)
    s = re.sub(r"\b\d{6,}\b", " ", s)
    s = re.sub(r"\b[A-Z0-9]{12,}\b", " ", s)
    s = re.sub(r"\bDE\d{2}[A-Z0-9]{10,}\b", " ", s)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"\s*\|\s*", " | ", s)
    return s.strip(" |")


def parse_amount(v: str) -> float:
    s = str(v).strip().replace("€", "").replace(" ", "")
    neg = s.startswith("-") or s.endswith("-")
    s = s.strip("-").replace(".", "").replace(",", ".")
    try:
        val = float(s)
    except ValueError:
        return 0.0
    return -val if neg else val


def parse_date(series: pd.Series) -> pd.Series:
    s = series.astype(str).str.strip()
    out = pd.to_datetime(s, format="%d.%m.%y", errors="coerce")
    out = out.fillna(pd.to_datetime(s, format="%d.%m.%Y", errors="coerce"))
    out = out.fillna(pd.to_datetime(s, format="%Y-%m-%d", errors="coerce"))
    return out


def infer_csv_month_name(csv_path: Path) -> str:
    try:
        df = load_csv(csv_path)
    except Exception:
        return ""
    date_col = None
    for col in ["Buchungstag", "Buchungsdatum", "Datum", "Date"]:
        if col in df.columns:
            date_col = col
            break
    if not date_col:
        return ""
    parsed = parse_date(df[date_col]).dropna()
    if parsed.empty:
        return ""
    month = parsed.dt.to_period("M").astype(str).mode()
    if month.empty:
        return ""
    return str(month.iloc[0])


def looks_like_running_balance(amount_series: pd.Series) -> bool:
    s = pd.to_numeric(amount_series, errors="coerce").dropna()
    if len(s) < 6:
        return False
    abs_s = s.abs()
    p_positive = float((s > 0).mean())
    p_large = float((abs_s > 200).mean())
    median_abs = float(abs_s.median()) if not abs_s.empty else 0.0
    return p_positive > 0.92 and p_large > 0.8 and median_abs > 300


def balance_to_transaction_amount(balance: pd.Series, date: pd.Series) -> pd.Series:
    b = pd.to_numeric(balance, errors="coerce")
    d = pd.to_datetime(date, errors="coerce")
    if b.isna().all():
        return b

    # Decide file order by date direction; Sparkasse exports are often newest -> oldest.
    non_na_dates = d.dropna()
    descending = True
    if len(non_na_dates) >= 2:
        descending = bool(non_na_dates.iloc[0] >= non_na_dates.iloc[-1])

    tx = b - b.shift(-1) if descending else b - b.shift(1)
    # Edge row without neighbor cannot be reconstructed.
    tx = tx.fillna(0.0)
    return tx


def merchant_signature(text: str) -> str:
    s = str(text).lower().replace("|", " ")
    s = re.sub(r"\b\d{2,}\b", " ", s)
    s = re.sub(r"[^a-zA-Z\u00C0-\u024F\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:48]


def transaction_signature(date: pd.Timestamp, amount: float, payee: str, purpose: str) -> str:
    d = pd.to_datetime(date, errors="coerce")
    date_part = d.strftime("%Y-%m-%d") if pd.notna(d) else ""
    amt = f"{float(amount):.2f}"
    payee_sig = merchant_signature(payee)
    purpose_sig = merchant_signature(purpose)
    return f"{date_part}|{amt}|{payee_sig}|{purpose_sig}"


def classify_from_text(text: str) -> tuple[str, float]:
    txt = str(text).lower()
    best = ("未分类", 0.0)
    for category, keywords in LOCAL_KEYWORDS.items():
        score = _keyword_score(txt, keywords) + _keyword_score(txt, COMPANY_RULES.get(category, [])) * 1.2
        if score > best[1]:
            best = (category, score)
    return best


def fetch_web_snippet(payee: str) -> str:
    q = quote_plus(f"{payee} company business type")
    url = f"https://api.duckduckgo.com/?q={q}&format=json&no_redirect=1&no_html=1"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return ""

    parts: List[str] = []
    abstract = str(payload.get("AbstractText", "")).strip()
    heading = str(payload.get("Heading", "")).strip()
    if heading:
        parts.append(heading)
    if abstract:
        parts.append(abstract)
    for topic in payload.get("RelatedTopics", [])[:5]:
        if isinstance(topic, dict):
            t = str(topic.get("Text", "")).strip()
            if t:
                parts.append(t)
    return " ".join(parts).strip()


def build_online_payee_memory(df: pd.DataFrame, state: Dict, enabled: bool) -> Dict[str, str]:
    web_mem = state.setdefault("web_memory", {})
    out: Dict[str, str] = {}
    if not enabled:
        for sig, info in web_mem.items():
            cat = str(info.get("category", ""))
            if cat:
                out[sig] = cat
        return out

    unique_payees = [str(x) for x in df.get("payee", pd.Series(dtype=str)).dropna().unique().tolist()]
    for payee in unique_payees:
        sig = merchant_signature(payee)
        if not sig:
            continue
        if sig in web_mem and web_mem[sig].get("category"):
            out[sig] = str(web_mem[sig]["category"])
            continue

        snippet = fetch_web_snippet(payee)
        cat, score = classify_from_text(f"{payee} {snippet}")
        if cat == "未分类" and score < 0.8:
            cat = classify_from_text(payee)[0]
        web_mem[sig] = {"payee": payee, "snippet": snippet[:600], "category": cat, "score": float(score)}
        if cat:
            out[sig] = cat
    return out


def _keyword_score(text: str, keywords: List[str]) -> float:
    score = 0.0
    for kw in keywords:
        if kw in text:
            score += 1.0
        else:
            score = max(score, SequenceMatcher(None, kw, text[: min(len(text), 96)]).ratio() * 0.35)
    return score


def suggest_category_for_purpose(
    purpose: str,
    payee: str,
    amount: float,
    learned_purpose: Dict[str, str],
    learned_payee: Dict[str, str],
    learned_web: Dict[str, str],
) -> str:
    if amount > 0:
        return "收入"

    payee_key = merchant_signature(payee)
    key = merchant_signature(purpose)
    if payee_key in learned_payee:
        return learned_payee[payee_key]
    if payee_key in learned_web:
        return learned_web[payee_key]
    if key in learned_purpose:
        return learned_purpose[key]

    txt = purpose.lower()
    payee_txt = payee.lower()
    full_txt = f"{payee_txt} {txt}".strip()

    for category, companies in COMPANY_RULES.items():
        if any(c in payee_txt for c in companies):
            return category

    best = ("未分类", 0.0)
    for category, keywords in LOCAL_KEYWORDS.items():
        score = _keyword_score(full_txt, keywords)
        score += _keyword_score(payee_txt, COMPANY_RULES.get(category, [])) * 1.2
        if score > best[1]:
            best = (category, score)
    return best[0] if best[1] >= 0.8 else "未分类"


def categorize_purposes(df: pd.DataFrame, state: Dict) -> pd.DataFrame:
    learned_purpose: Dict[str, str] = state.get("purpose_memory", {})
    learned_payee: Dict[str, str] = state.get("payee_memory", {})
    learned_web: Dict[str, str] = state.get("web_memory", {})
    out = df.copy()
    web_payee_map = {}
    for sig, info in learned_web.items():
        cat = str(info.get("category", ""))
        if cat:
            web_payee_map[sig] = cat
    out["suggested_category"] = out.apply(
        lambda r: suggest_category_for_purpose(
            str(r["purpose"]),
            str(r.get("payee", "")),
            float(r["amount"]),
            learned_purpose,
            learned_payee,
            web_payee_map,
        ),
        axis=1,
    )
    out["category"] = out["suggested_category"]
    return out


def _extract_payee(purpose: str) -> str:
    parts = [x.strip() for x in str(purpose).split("|") if x.strip()]
    if not parts:
        return ""
    return parts[-1]


def confirm_all_transactions(df: pd.DataFrame, state: Dict, interactive: bool) -> pd.DataFrame:
    if not interactive:
        # Non-interactive mode: accept AI suggestions directly.
        for r in df.itertuples(index=False):
            cat = str(r.category)
            if cat not in {"未分类", "收入"}:
                state.setdefault("purpose_memory", {})[merchant_signature(str(r.purpose))] = cat
                state.setdefault("payee_memory", {})[merchant_signature(str(getattr(r, "payee", "")))] = cat
        return df

    rows = df.sort_values("date", ascending=False).reset_index(drop=True).copy()
    if "is_new_tx" in rows.columns:
        # Incremental confirmation applies only to new expense rows.
        pending_mask = (rows["is_new_tx"] == True) & (pd.to_numeric(rows["amount"], errors="coerce") < 0)
        pending_idx = rows.index[pending_mask].tolist()
    else:
        pending_idx = rows.index[pd.to_numeric(rows["amount"], errors="coerce") < 0].tolist()
    indexed_cats = {str(i + 1): c for i, c in enumerate(CATEGORIES)}
    cat_menu = " / ".join([f"{i}:{c}" for i, c in indexed_cats.items()])

    print(f"\\n开始逐笔确认分类，本次新增 {len(pending_idx)} 条（总记录 {len(rows)}）。")
    print("操作: 回车=接受建议, 输入序号=改分类, 输入 s=跳过保持建议。\\n")
    for pos, i in enumerate(pending_idx):
        r = rows.loc[i]
        payee = str(r.get("payee", "")) or _extract_payee(r["purpose"])
        amount = float(r["amount"])
        suggested = str(r["suggested_category"])
        print(f"[{pos+1}/{len(pending_idx)}] 日期:{r['date'].strftime('%Y-%m-%d')} 金额:{amount:.2f} EUR")
        print(f"用途: {r['purpose']}")
        print(f"收款方: {payee}")
        print(f"建议分类: {suggested}")
        ans = input(f"确认分类 ({cat_menu}) > ").strip()
        final_cat = suggested
        if ans in indexed_cats:
            final_cat = indexed_cats[ans]
        elif ans.lower() == "s" or ans == "":
            final_cat = suggested
        rows.at[i, "category"] = final_cat
        if final_cat not in {"未分类", "收入"}:
            state.setdefault("purpose_memory", {})[merchant_signature(str(r["purpose"]))] = final_cat
            state.setdefault("payee_memory", {})[merchant_signature(str(payee))] = final_cat
        print("")

    return rows


def detect_subscriptions(df: pd.DataFrame) -> List[SubscriptionCandidate]:
    exp = df[df["amount"] < 0].copy()
    if exp.empty:
        return []

    exp["month"] = exp["date"].dt.to_period("M").astype(str)
    exp["sig"] = exp["purpose"].apply(merchant_signature)

    rows: List[SubscriptionCandidate] = []
    for sig, frame in exp.groupby("sig"):
        if not sig:
            continue
        months = frame["month"].nunique()
        if months < 2:
            continue
        avg_amount = float((-frame["amount"]).mean())
        rows.append(SubscriptionCandidate(signature=sig, avg_amount=avg_amount, months=int(months)))

    rows.sort(key=lambda x: (x.months, x.avg_amount), reverse=True)
    return rows


def detect_subscription_candidates_strict(df: pd.DataFrame) -> List[Dict]:
    exp = df[df["amount"] < 0].copy()
    if exp.empty:
        return []

    exp["month"] = exp["date"].dt.to_period("M").astype(str)
    exp["sig"] = exp.apply(
        lambda r: merchant_signature(f"{str(r.get('payee', ''))} {str(r.get('purpose', ''))}"), axis=1
    )
    exp["abs_amount_2"] = exp["amount"].abs().round(2)

    rows: List[Dict] = []
    grouped = exp.groupby(["sig", "abs_amount_2"], dropna=False)
    for (sig, amt), frame in grouped:
        if not sig:
            continue
        months = sorted(frame["month"].dropna().unique().tolist())
        if len(months) < 2:
            continue
        sample = frame.iloc[0]
        rows.append(
            {
                "signature": str(sig),
                "amount": float(amt),
                "months": months,
                "months_count": len(months),
                "payee": str(sample.get("payee", "")),
                "purpose": str(sample.get("purpose", "")),
                "status": "pending",
            }
        )
    rows.sort(key=lambda x: (x["months_count"], x["amount"]), reverse=True)
    return rows


def load_state(path: Path) -> Dict:
    if not path.exists():
        return {
            "subscriptions": {},
            "purpose_memory": {},
            "payee_memory": {},
            "web_memory": {},
            "seen_tx_keys": [],
        }
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        content.setdefault("subscriptions", {})
        content.setdefault("purpose_memory", {})
        content.setdefault("payee_memory", {})
        content.setdefault("web_memory", {})
        content.setdefault("seen_tx_keys", [])
        return content
    except Exception:
        return {
            "subscriptions": {},
            "purpose_memory": {},
            "payee_memory": {},
            "web_memory": {},
            "seen_tx_keys": [],
        }


def save_state(path: Path, state: Dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def run_subscription_survey(df: pd.DataFrame, state: Dict, interactive: bool) -> List[str]:
    notes: List[str] = []
    latest_month = df["date"].dt.to_period("M").astype(str).max()
    candidates = detect_subscriptions(df)

    for c in candidates:
        if c.signature in state["subscriptions"]:
            continue
        question = f"发现可能订阅: {c.signature}，月均 {c.avg_amount:.2f} EUR，出现 {c.months} 个月。是否确认为订阅？(y/n)"
        answer = "n"
        if interactive:
            answer = input(question + " ").strip().lower()
        notes.append(question + f" answer={answer}")
        if answer == "y":
            state["subscriptions"][c.signature] = {
                "active": True,
                "avg_amount": c.avg_amount,
                "confirmed_month": latest_month,
                "last_seen_month": latest_month,
            }

    active_sigs = set(df[df["amount"] < 0]["purpose"].apply(merchant_signature).tolist())
    for sig, info in state["subscriptions"].items():
        if not info.get("active", True):
            continue
        if sig in active_sigs:
            info["last_seen_month"] = latest_month
            continue
        question = f"订阅 {sig} 在 {latest_month} 未出现。是否已取消？(y/n)"
        answer = "n"
        if interactive:
            answer = input(question + " ").strip().lower()
        notes.append(question + f" answer={answer}")
        if answer == "y":
            info["active"] = False
            info["canceled_month"] = latest_month

    return notes


def build_report(frame: pd.DataFrame, out_dir: Path) -> Dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    for old_csv in out_dir.glob("*.csv"):
        try:
            old_csv.unlink()
        except Exception:
            pass

    df = frame.copy()
    df["month"] = df["date"].dt.to_period("M").astype(str)
    df["income"] = df["amount"].where(df["amount"] > 0, 0.0)
    df["expense"] = (-df["amount"]).where(df["amount"] < 0, 0.0)
    df["net"] = df["income"] - df["expense"]

    monthly = df.groupby("month", as_index=False)[["income", "expense", "net"]].sum().sort_values("month")
    categories = (
        df[df["amount"] < 0]
        .groupby("category", as_index=False)["expense"]
        .sum()
        .sort_values("expense", ascending=False)
    )

    total_income = float(df["income"].sum())
    total_expense = float(df["expense"].sum())
    total_net = total_income - total_expense
    savings_rate = (total_net / total_income * 100.0) if total_income > 0 else 0.0

    top_exp = df[df["amount"] < 0].copy().sort_values("amount").head(5)[["date", "payee", "purpose", "category", "amount"]]

    transactions_export = df[["date", "amount", "suggested_category", "category", "payee", "purpose", "month"]].copy()
    transactions_export["date"] = transactions_export["date"].dt.strftime("%Y-%m-%d")

    category_total = float(categories["expense"].sum()) if not categories.empty else 0.0
    category_rows = []
    for r in categories.itertuples(index=False):
        pct = (float(r.expense) / category_total * 100.0) if category_total > 0 else 0.0
        category_rows.append({"category": str(r.category), "expense": float(r.expense), "pct": pct})

    subscription_candidates = detect_subscription_candidates_strict(df)

    report_data = {
        "kpi": {
            "total_income": total_income,
            "total_expense": total_expense,
            "net": total_net,
            "savings_rate": savings_rate,
        },
        "monthly": [
            {
                "month": str(r.month),
                "income": float(r.income),
                "expense": float(r.expense),
                "net": float(r.net),
            }
            for r in monthly.itertuples(index=False)
        ],
        "categories": category_rows,
        "transactions": transactions_export.to_dict(orient="records"),
        "top_expenses": [
            {
                "date": r.date.strftime("%Y-%m-%d") if hasattr(r.date, "strftime") else str(r.date),
                "payee": str(r.payee),
                "purpose": str(r.purpose),
                "category": str(r.category),
                "amount": float(r.amount),
            }
            for r in top_exp.itertuples(index=False)
        ],
        "subscription_candidates": subscription_candidates,
    }

    (out_dir / "report_data.json").write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")
    return report_data


def write_dashboard_html(out_dir: Path, report_data: Dict, subscriptions: List[Dict]) -> Path:
    payload = {"report": report_data, "subscriptions": subscriptions, "categories": CATEGORIES}
    data_js = json.dumps(payload, ensure_ascii=False)
    static_tx = report_data.get("transactions", [])[:300]
    static_cat = report_data.get("categories", [])
    static_sub = subscriptions

    def _num(v: object, default: float = 0.0) -> float:
        try:
            if v is None:
                return default
            if isinstance(v, str) and not v.strip():
                return default
            return float(v)
        except Exception:
            return default

    static_tx_rows = "".join(
        [
            f"<tr><td>{html.escape(str(r.get('date','')))}</td><td>{html.escape(str(r.get('payee','')))}</td><td>{html.escape(str(r.get('purpose','')))}</td><td>{html.escape(str(r.get('category','')))}</td><td class='amt'>{_num(r.get('amount',0)):.2f}</td></tr>"
            for r in static_tx
        ]
    )
    static_cat_rows = "".join(
        [
            f"<tr><td>{html.escape(str(r.get('category','')))}</td><td class='amt'>{_num(r.get('expense',0)):.2f}</td><td class='amt'>{_num(r.get('pct',0)):.1f}%</td></tr>"
            for r in static_cat
        ]
    )
    static_sub_rows = "".join(
        [
            f"<tr><td>{html.escape(str(r.get('signature','')))}</td><td>{'Yes' if bool(r.get('active',True)) else 'No'}</td><td class='amt'>{_num(r.get('avg_amount',0)):.2f}</td><td>{html.escape(str(r.get('last_seen_month','')))}</td><td>{html.escape(str(r.get('canceled_month','')))}</td></tr>"
            for r in static_sub
        ]
    )

    html_template = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>OpenClaw 财务报表</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    :root {{ --bg:#f4f7fb; --card:#fff; --line:#dbe3ef; --ink:#111827; --muted:#64748b; --brand:#0b57d0; }}
    body{{font-family:'Segoe UI',Arial,sans-serif;background:var(--bg);color:var(--ink);margin:0;padding:20px}}
    .wrap{{max-width:1280px;margin:0 auto}}
    .kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:12px}}
    .kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}}
    .kpi .t{{font-size:12px;color:var(--muted)}}
    .kpi .v{{font-size:24px;font-weight:700;margin-top:4px}}
    .tabs{{display:flex;gap:8px;margin:8px 0 12px}}
    .tab-btn{{border:1px solid var(--line);background:#eef3fb;padding:8px 12px;border-radius:8px;cursor:pointer}}
    .tab-btn.active{{background:var(--card);color:var(--brand);font-weight:600}}
    .tab{{display:none}}
    .tab.active{{display:block}}
    .grid2{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
    .card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px}}
    .links a{{display:inline-block;margin:0 10px 8px 0;color:var(--brand);text-decoration:none}}
    table{{width:100%;border-collapse:collapse;font-size:13px}}
    th,td{{border-bottom:1px solid #edf1f7;padding:8px;text-align:left}}
    th.sortable{{cursor:pointer}}
    tbody tr:nth-child(even){{background:#fafcff}}
    .amt{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
    .purpose-cell{{max-width:560px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
    .amt.neg{{color:#c62828}}
    .amt.pos{{color:#2e7d32}}
    .toolbar{{display:flex;gap:8px;align-items:center;margin-bottom:8px;flex-wrap:wrap}}
    input,select,button{{border:1px solid var(--line);border-radius:6px;padding:6px 8px;background:#fff}}
    .pager{{display:flex;gap:6px;justify-content:flex-end;margin-top:8px}}
    @media(max-width:1000px){{.kpis{{grid-template-columns:1fr 1fr}} .grid2{{grid-template-columns:1fr}}}}
  </style>
</head>
<body>
<div class="wrap">
  <div id="staticFallback" class="card" style="margin-bottom:12px">
    <h3 style="margin:4px 0 10px">Static Fallback Report</h3>
    <div style="color:#64748b;margin-bottom:8px">If interactive JS fails, this section still shows your data.</div>
    <h4 style="margin:8px 0">Transactions (Top 300)</h4>
    <table><thead><tr><th>Date</th><th>Payee</th><th>Purpose</th><th>Category</th><th class="amt">Amount</th></tr></thead><tbody>{static_tx_rows}</tbody></table>
    <h4 style="margin:10px 0">Category Summary</h4>
    <table><thead><tr><th>Category</th><th class="amt">Expense</th><th class="amt">Share</th></tr></thead><tbody>{static_cat_rows}</tbody></table>
    <h4 style="margin:10px 0">Subscriptions</h4>
    <table><thead><tr><th>Signature</th><th>Active</th><th class="amt">Avg</th><th>Last Seen</th><th>Canceled</th></tr></thead><tbody>{static_sub_rows}</tbody></table>
  </div>

  <div class="card" style="margin-bottom:10px">
    <div class="toolbar">
      <label for="langSelect" id="langLabel">Language</label>
      <select id="langSelect">
        <option value="zh">中文</option>
        <option value="en">English</option>
        <option value="de">Deutsch</option>
      </select>
      <button id="resetMemoryBtn" type="button">重置本地记忆</button>
    </div>
  </div>
  <details class="card" style="margin-bottom:10px">
    <summary id="dataEntrySummary" style="cursor:pointer;color:var(--muted)">数据入口</summary>
    <div class="links" style="margin-top:8px">
      <a id="jsonLinkText" href="report_data.json" target="_blank">JSON API 数据</a>
      <a id="surveyLogText" href="subscription_survey_log.txt" target="_blank">订阅问卷日志</a>
    </div>
  </details>

  <div class="kpis">
    <div class="kpi"><div class="t">总收入</div><div class="v" id="kpiIncome"></div></div>
    <div class="kpi"><div class="t">总支出</div><div class="v" id="kpiExpense"></div></div>
    <div class="kpi"><div class="t">净结余</div><div class="v" id="kpiNet"></div></div>
    <div class="kpi"><div class="t">储蓄率</div><div class="v" id="kpiRate"></div></div>
  </div>

  <div class="tabs">
    <button id="tabBtnDash" class="tab-btn active" data-tab="dash">仪表盘</button>
    <button id="tabBtnTx" class="tab-btn" data-tab="tx">交易明细</button>
    <button id="tabBtnCat" class="tab-btn" data-tab="cat">分类汇总</button>
    <button id="tabBtnSub" class="tab-btn" data-tab="sub">订阅管理</button>
  </div>

  <section class="tab active" id="tab-dash">
    <div class="card" style="margin-bottom:12px">
      <div class="toolbar">
        <label id="dashMonthLabel" for="dashMonthFilter">月份视图</label>
        <select id="dashMonthFilter"><option value="">全部月份</option></select>
      </div>
    </div>
    <div class="grid2">
      <div class="card"><canvas id="cashflowChart" height="180"></canvas></div>
      <div class="card"><canvas id="categoryChart" height="180"></canvas></div>
    </div>
    <div class="card" style="margin-top:12px">
      <h3 id="top5Title" style="margin:4px 0 10px">最大单笔支出 Top 5</h3>
      <table id="topExpenseTable"></table>
    </div>
  </section>

  <section class="tab" id="tab-tx">
    <div class="card">
      <div class="toolbar">
        <input id="searchInput" placeholder="搜索用途/类别" />
        <select id="monthFilter"><option value="">全部月份</option></select>
        <select id="categoryFilter"><option value="">全部类别</option></select>
        <button id="exportEdits">导出分类修改</button>
      </div>
      <table id="txTable"></table>
      <div class="pager">
        <button id="prevPage">上一页</button>
        <span id="pageInfo"></span>
        <button id="nextPage">下一页</button>
      </div>
    </div>
  </section>

  <section class="tab" id="tab-cat">
    <div class="card">
      <table id="catTable"></table>
    </div>
  </section>

  <section class="tab" id="tab-sub">
    <div class="card">
      <div id="subAlerts" style="margin-bottom:10px"></div>
      <h3 id="subConfirmedTitle" style="margin:4px 0 10px">已确认订阅</h3>
      <table id="subTable"></table>
      <h3 id="subCandidateTitle" style="margin:14px 0 10px">候选订阅（同用途同金额跨月）</h3>
      <table id="candTable"></table>
      <div style="margin-top:10px">
        <button id="exportSubDecisions">导出订阅判断</button>
      </div>
    </div>
  </section>
</div>

<script>
try {{
  const fb = document.getElementById('staticFallback');
  if (fb) fb.style.display = 'none';
}} catch (_) {{}}
const DATA = {data_js};
const report = DATA.report;
const categories = DATA.categories;
let txRows = [...report.transactions];
let candidateRows = [...(report.subscription_candidates || [])];
let page = 1;
const pageSize = 20;
let sortKey = 'date';
let sortDir = 'desc';
let dashMonth = '';
let cashflowChart = null;
let categoryChart = null;
const STORE_PREFIX = 'finance_v2';
function storeKey(name) {{ return `${{STORE_PREFIX}}_${{name}}`; }}
const MEM_STORE = {{}};
function storeGet(k) {{
  try {{ return window.localStorage.getItem(k); }} catch (_) {{ return Object.prototype.hasOwnProperty.call(MEM_STORE, k) ? MEM_STORE[k] : null; }}
}}
function storeSet(k, v) {{
  try {{ window.localStorage.setItem(k, v); }} catch (_) {{ MEM_STORE[k] = String(v); }}
}}
function storeRemove(k) {{
  try {{ window.localStorage.removeItem(k); }} catch (_) {{ delete MEM_STORE[k]; }}
}}
function storeKeys() {{
  try {{
    const keys = [];
    for (let i = 0; i < window.localStorage.length; i += 1) {{
      const k = window.localStorage.key(i);
      if (k) keys.push(k);
    }}
    return keys;
  }} catch (_) {{
    return Object.keys(MEM_STORE);
  }}
}}
let currentLang = storeGet(storeKey('lang')) || 'zh';
let allCategories = [];

const I18N = {{
  zh: {{
    yes: '是', no: '否', pending: '待判断', is_sub: '是订阅', not_sub: '非订阅',
    alert_missing: '提醒：以下订阅在最新月份未出现，请确认是否已取消。',
    no_alert: '最新月份订阅状态正常。',
    language: '语言',
    data_entry: '数据入口',
    json_api: 'JSON API 数据',
    survey_log: '订阅问卷日志',
    tab_dash: '仪表盘', tab_tx: '交易明细', tab_cat: '分类汇总', tab_sub: '订阅管理',
    month_view: '月份视图', all_months: '全部月份', all_categories: '全部类别',
    top5: '最大单笔支出 Top 5', search_placeholder: '搜索用途/收款方/类别',
    export_edits: '导出分类修改', prev: '上一页', next: '下一页',
    sub_confirmed: '已确认订阅', sub_candidates: '候选订阅（同用途同金额跨月）', export_sub: '导出订阅判断',
    custom_category: '手动输入类别...',
    reset_memory: '重置本地记忆'
  }},
  en: {{
    yes: 'Yes', no: 'No', pending: 'Pending', is_sub: 'Subscription', not_sub: 'Not Subscription',
    alert_missing: 'Alert: The following subscriptions did not appear in the latest month. Please confirm cancellation.',
    no_alert: 'No missing subscriptions in latest month.',
    language: 'Language',
    data_entry: 'Data Entry',
    json_api: 'JSON API Data',
    survey_log: 'Subscription Survey Log',
    tab_dash: 'Dashboard', tab_tx: 'Transactions', tab_cat: 'Categories', tab_sub: 'Subscriptions',
    month_view: 'Month View', all_months: 'All Months', all_categories: 'All Categories',
    top5: 'Top 5 Expenses', search_placeholder: 'Search purpose/payee/category',
    export_edits: 'Export Category Edits', prev: 'Prev', next: 'Next',
    sub_confirmed: 'Confirmed Subscriptions', sub_candidates: 'Subscription Candidates (same purpose and amount)',
    export_sub: 'Export Subscription Decisions', custom_category: 'Custom category...',
    reset_memory: 'Reset Local Memory'
  }},
  de: {{
    yes: 'Ja', no: 'Nein', pending: 'Ausstehend', is_sub: 'Abo', not_sub: 'Kein Abo',
    alert_missing: 'Hinweis: Folgende Abos sind im letzten Monat nicht erschienen. Bitte Kündigung prüfen.',
    no_alert: 'Keine fehlenden Abos im letzten Monat.',
    language: 'Sprache',
    data_entry: 'Dateneinstieg',
    json_api: 'JSON-API Daten',
    survey_log: 'Abo-Umfrageprotokoll',
    tab_dash: 'Dashboard', tab_tx: 'Buchungen', tab_cat: 'Kategorien', tab_sub: 'Abos',
    month_view: 'Monatsansicht', all_months: 'Alle Monate', all_categories: 'Alle Kategorien',
    top5: 'Top 5 Ausgaben', search_placeholder: 'Suche Verwendungszweck/Empfänger/Kategorie',
    export_edits: 'Kategorie-Änderungen exportieren', prev: 'Zurück', next: 'Weiter',
    sub_confirmed: 'Bestätigte Abos', sub_candidates: 'Abo-Kandidaten (gleicher Zweck und Betrag)',
    export_sub: 'Abo-Entscheidungen exportieren', custom_category: 'Eigene Kategorie...',
    reset_memory: 'Lokalen Speicher zurücksetzen'
  }}
}};

function tr(k) {{
  return (I18N[currentLang] && I18N[currentLang][k]) || (I18N.zh[k]) || k;
}}

function txEditKey(r) {{
  return `${{r.date}}|${{r.payee||''}}|${{r.purpose}}|${{Number(r.amount).toFixed(2)}}`;
}}

function loadStoreJSON(key, fallback) {{
  try {{
    const raw = storeGet(storeKey(key));
    if (!raw) return fallback;
    const parsed = JSON.parse(raw);
    return parsed == null ? fallback : parsed;
  }} catch (_) {{
    return fallback;
  }}
}}

function loadCustomCategories() {{
  return loadStoreJSON('finance_custom_categories', []);
}}

function saveCustomCategories(list) {{
  storeSet(storeKey('finance_custom_categories'), JSON.stringify([...new Set(list)]));
}}

function rebuildAllCategories() {{
  const fromRows = txRows.map(r => r.category).filter(Boolean);
  allCategories = [...new Set([...categories, ...fromRows, ...loadCustomCategories()])];
}}

function loadSavedCategoryEdits() {{
  const saved = loadStoreJSON('category_edits', {{}});
  txRows = txRows.map(r => {{
    const k = txEditKey(r);
    if (saved[k]) return {{...r, category: saved[k]}};
    return r;
  }});
}}

function persistCategoryEdit(row, category) {{
  const saved = loadStoreJSON('category_edits', {{}});
  saved[txEditKey(row)] = category;
  storeSet(storeKey('category_edits'), JSON.stringify(saved));
}}

const euro = (n) => '€ ' + Number(n).toLocaleString('de-DE', {{minimumFractionDigits:2, maximumFractionDigits:2}});

function setKPI() {{
  const rows = getDashRows();
  const income = rows.filter(r => Number(r.amount) > 0).reduce((s, r) => s + Number(r.amount), 0);
  const expense = rows.filter(r => Number(r.amount) < 0).reduce((s, r) => s + Math.abs(Number(r.amount)), 0);
  const net = income - expense;
  const rate = income > 0 ? (net / income * 100) : 0;
  document.getElementById('kpiIncome').textContent = euro(income);
  document.getElementById('kpiExpense').textContent = euro(expense);
  document.getElementById('kpiNet').textContent = euro(net);
  document.getElementById('kpiRate').textContent = `${{rate.toFixed(1)}}%`;
}}

function getDashRows() {{
  if (!dashMonth) return txRows;
  return txRows.filter(r => r.month === dashMonth);
}}

function initTabs() {{
  document.querySelectorAll('.tab-btn').forEach(btn => {{
    btn.addEventListener('click', () => {{
      document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById(`tab-${{btn.dataset.tab}}`).classList.add('active');
    }});
  }});
}}

function drawCharts() {{
  if (typeof Chart === 'undefined') {{
    return;
  }}
  try {{
  const rows = getDashRows();
  const monthlyMap = new Map();
  rows.forEach(r => {{
    const m = r.month;
    if (!monthlyMap.has(m)) monthlyMap.set(m, {{income:0, expense:0}});
    const cur = monthlyMap.get(m);
    if (Number(r.amount) > 0) cur.income += Number(r.amount);
    if (Number(r.amount) < 0) cur.expense += Math.abs(Number(r.amount));
  }});
  const months = [...monthlyMap.keys()].sort();
  const incomes = months.map(m => monthlyMap.get(m).income);
  const expenses = months.map(m => monthlyMap.get(m).expense);

  if (cashflowChart) cashflowChart.destroy();
  cashflowChart = new Chart(document.getElementById('cashflowChart'), {{
    type: 'bar',
    data: {{
      labels: months,
      datasets: [
        {{label:'收入', data:incomes, backgroundColor:'#2e7d32'}},
        {{label:'支出', data:expenses, backgroundColor:'#d32f2f'}}
      ]
    }},
    options: {{
      responsive:true,
      scales: {{
        y: {{title: {{display:true, text:'金额 (€)'}}}}
      }}
    }}
  }});

  const valueLabelPlugin = {{
    id: 'valueLabelPlugin',
    afterDatasetsDraw(chart) {{
      const ctx = chart.ctx;
      ctx.save();
      ctx.fillStyle = '#334155';
      ctx.font = '12px Segoe UI';
      const meta = chart.getDatasetMeta(0);
      const bars = chart.data.datasets[0].data || [];
      meta.data.forEach((bar, i) => {{
        const v = bars[i] || 0;
        ctx.fillText(euro(v), bar.x + 6, bar.y + 4);
      }});
      ctx.restore();
    }}
  }};

  const expRows = rows.filter(r => Number(r.amount) < 0);
  const catMap = new Map();
  expRows.forEach(r => catMap.set(r.category, (catMap.get(r.category) || 0) + Math.abs(Number(r.amount))));
  const catRows = [...catMap.entries()].map(([category, expense]) => ({{category, expense}})).sort((a,b)=>b.expense-a.expense);
  const catTotal = catRows.reduce((s,r)=>s+r.expense,0);
  if (categoryChart) categoryChart.destroy();
  categoryChart = new Chart(document.getElementById('categoryChart'), {{
    type: 'bar',
    data: {{
      labels: catRows.map(x => x.category),
      datasets: [{{label:'支出金额 (€)', data: catRows.map(x => x.expense), backgroundColor:'#ff8f00'}}]
    }},
    options: {{
      indexAxis: 'y',
      plugins: {{
        tooltip: {{
          callbacks: {{
            label: (ctx) => {{
              const v = Number(ctx.raw||0);
              const pct = catTotal>0 ? (v/catTotal*100) : 0;
              return `${{euro(v)}} (${{pct.toFixed(1)}}%)`;
            }}
          }}
        }}
      }}
    }},
    plugins: [valueLabelPlugin]
  }});
  }} catch (err) {{
    console.error('drawCharts failed:', err);
  }}
}}

function renderTopExpense() {{
  const t = document.getElementById('topExpenseTable');
  const rows = getDashRows().filter(r => Number(r.amount) < 0).sort((a,b)=>Number(a.amount)-Number(b.amount)).slice(0,5);
  t.innerHTML = `<thead><tr><th>日期</th><th>收款方</th><th>用途</th><th>类别</th><th class="amt">金额</th></tr></thead><tbody>${{rows.map(r => `<tr><td>${{r.date}}</td><td>${{r.payee || ''}}</td><td>${{r.purpose}}</td><td>${{r.category}}</td><td class="amt neg">${{euro(r.amount)}}</td></tr>`).join('')}}</tbody>`;
}}

function setupFilters() {{
  const monthSel = document.getElementById('monthFilter');
  const monthList = [...new Set(txRows.map(r => r.month))].sort();
  monthList.forEach(m => {{
    const o = document.createElement('option'); o.value = m; o.textContent = m; monthSel.appendChild(o);
  }});
  const dashMonthSel = document.getElementById('dashMonthFilter');
  monthList.forEach(m => {{
    const o = document.createElement('option'); o.value = m; o.textContent = m; dashMonthSel.appendChild(o);
  }});

  refreshCategoryFilterOptions();
  const catSel = document.getElementById('categoryFilter');

  document.getElementById('searchInput').addEventListener('input', () => {{ page = 1; renderTx(); }});
  monthSel.addEventListener('change', () => {{ page = 1; renderTx(); }});
  catSel.addEventListener('change', () => {{ page = 1; renderTx(); }});

  document.getElementById('prevPage').addEventListener('click', () => {{ page = Math.max(1, page - 1); renderTx(); }});
  document.getElementById('nextPage').addEventListener('click', () => {{ page += 1; renderTx(); }});
  document.getElementById('exportEdits').addEventListener('click', exportEdits);
  dashMonthSel.addEventListener('change', () => {{
    dashMonth = dashMonthSel.value;
    setKPI();
    drawCharts();
    renderTopExpense();
  }});
  document.getElementById('exportSubDecisions').addEventListener('click', exportSubDecisions);
}}

function refreshCategoryFilterOptions() {{
  rebuildAllCategories();
  const catSel = document.getElementById('categoryFilter');
  const current = catSel.value;
  catSel.innerHTML = `<option value="">${{tr('all_categories')}}</option>`;
  allCategories.forEach(c => {{
    const o = document.createElement('option');
    o.value = c;
    o.textContent = c;
    catSel.appendChild(o);
  }});
  if (current && [...catSel.options].some(o => o.value === current)) catSel.value = current;
}}

function setupLanguage() {{
  const sel = document.getElementById('langSelect');
  const resetBtn = document.getElementById('resetMemoryBtn');
  sel.value = currentLang;
  sel.addEventListener('change', () => {{
    currentLang = sel.value;
    storeSet(storeKey('lang'), currentLang);
    applyLanguage();
  }});
  resetBtn.addEventListener('click', () => {{
    storeKeys().forEach(k => {{
      if (k.startsWith(STORE_PREFIX + '_') || k === 'finance_lang' || k === 'category_edits' || k === 'subscription_decisions' || k === 'finance_custom_categories') {{
        storeRemove(k);
      }}
    }});
    location.reload();
  }});
  applyLanguage();
}}

function applyLanguage() {{
  document.getElementById('langLabel').textContent = tr('language');
  document.getElementById('dataEntrySummary').textContent = tr('data_entry');
  document.getElementById('jsonLinkText').textContent = tr('json_api');
  document.getElementById('surveyLogText').textContent = tr('survey_log');
  document.getElementById('tabBtnDash').textContent = tr('tab_dash');
  document.getElementById('tabBtnTx').textContent = tr('tab_tx');
  document.getElementById('tabBtnCat').textContent = tr('tab_cat');
  document.getElementById('tabBtnSub').textContent = tr('tab_sub');
  document.getElementById('dashMonthLabel').textContent = tr('month_view');
  document.getElementById('top5Title').textContent = tr('top5');
  document.getElementById('searchInput').placeholder = tr('search_placeholder');
  document.getElementById('exportEdits').textContent = tr('export_edits');
  document.getElementById('prevPage').textContent = tr('prev');
  document.getElementById('nextPage').textContent = tr('next');
  document.getElementById('subConfirmedTitle').textContent = tr('sub_confirmed');
  document.getElementById('subCandidateTitle').textContent = tr('sub_candidates');
  document.getElementById('exportSubDecisions').textContent = tr('export_sub');
  document.getElementById('resetMemoryBtn').textContent = tr('reset_memory');
  const monthFilter = document.getElementById('monthFilter');
  if (monthFilter.options.length) monthFilter.options[0].textContent = tr('all_months');
  const dashMonthFilter = document.getElementById('dashMonthFilter');
  if (dashMonthFilter.options.length) dashMonthFilter.options[0].textContent = tr('all_months');
  refreshCategoryFilterOptions();
  renderTx();
  renderCategoryTable();
  renderSubTable();
}}

function filteredTx() {{
  const q = document.getElementById('searchInput').value.trim().toLowerCase();
  const m = document.getElementById('monthFilter').value;
  const c = document.getElementById('categoryFilter').value;
  let rows = txRows.filter(r => (!m || r.month === m) && (!c || r.category === c));
  if (q) rows = rows.filter(r => r.purpose.toLowerCase().includes(q) || (r.payee || '').toLowerCase().includes(q) || r.category.toLowerCase().includes(q));

  rows.sort((a,b) => {{
    let av = a[sortKey], bv = b[sortKey];
    if (sortKey === 'amount') {{ av = Number(av); bv = Number(bv); }}
    if (sortKey === 'date') {{ av = a.date; bv = b.date; }}
    if (av < bv) return sortDir === 'asc' ? -1 : 1;
    if (av > bv) return sortDir === 'asc' ? 1 : -1;
    return 0;
  }});
  return rows;
}}

function renderTx() {{
  const rows = filteredTx();
  const maxPage = Math.max(1, Math.ceil(rows.length / pageSize));
  page = Math.min(page, maxPage);
  const start = (page - 1) * pageSize;
  const pageRows = rows.slice(start, start + pageSize);

  const header = [
    ['date','日期'], ['payee','收款方'], ['purpose','用途'], ['category','类别'], ['amount','金额 (€)']
  ];

  const thead = `<thead><tr>${{header.map(h => `<th class="${{h[0] !== 'purpose' ? 'sortable' : ''}}" data-key="${{h[0]}}">${{h[1]}}</th>`).join('')}}</tr></thead>`;

  const tbody = pageRows.length ? `<tbody>${{pageRows.map((r,idx) => {{
    const absIndex = start + idx;
    const options = allCategories.map(c => `<option value="${{c}}" ${{c===r.category?'selected':''}}>${{c}}</option>`).join('') + `<option value="__custom__">${{tr('custom_category')}}</option>`;
    const shortPurpose = r.purpose.length > 88 ? r.purpose.slice(0, 88) + '…' : r.purpose;
    return `<tr>
      <td>${{r.date}}</td>
      <td>${{r.payee || ''}}</td>
      <td class="purpose-cell" title="${{r.purpose.replace(/"/g,'&quot;')}}">${{shortPurpose}}</td>
      <td><select data-row="${{absIndex}}" class="cat-edit">${{options}}</select></td>
      <td class="amt ${{Number(r.amount)<0?'neg':'pos'}}">${{euro(r.amount)}}</td>
    </tr>`;
  }}).join('')}}</tbody>` : `<tbody><tr><td colspan="5" style="color:#64748b">No data</td></tr></tbody>`;

  const t = document.getElementById('txTable');
  t.innerHTML = thead + tbody;
  document.getElementById('pageInfo').textContent = `第 ${{page}} / ${{maxPage}} 页`;

  t.querySelectorAll('th.sortable').forEach(th => th.addEventListener('click', () => {{
    const k = th.dataset.key;
    if (!k) return;
    if (sortKey === k) sortDir = sortDir === 'asc' ? 'desc' : 'asc';
    else {{ sortKey = k; sortDir = 'asc'; }}
    renderTx();
  }}));

  t.querySelectorAll('.cat-edit').forEach(sel => sel.addEventListener('change', (e) => {{
    const i = Number(e.target.dataset.row);
    const globalRow = rows[start + (i-start)];
    if (!globalRow) return;
    let chosen = e.target.value;
    if (chosen === '__custom__') {{
      const typed = prompt(tr('custom_category'), globalRow.category || '');
      if (!typed || !typed.trim()) {{ renderTx(); return; }}
      chosen = typed.trim();
      const custom = loadCustomCategories();
      custom.push(chosen);
      saveCustomCategories(custom);
      rebuildAllCategories();
      refreshCategoryFilterOptions();
    }}
    const samePayee = txRows.filter(x => (x.payee||'') === (globalRow.payee||'') && (x.payee||'').trim() !== '');
    const targets = samePayee.length ? samePayee : txRows.filter(x => x.date===globalRow.date && x.purpose===globalRow.purpose && (x.payee||'')===(globalRow.payee||'') && Number(x.amount)===Number(globalRow.amount));
    targets.forEach(target => {{
      target.category = chosen;
      persistCategoryEdit(target, chosen);
    }});
    renderCategoryTable();
    renderTx();
  }}));
}}

function renderCategoryTable() {{
  const exp = txRows.filter(r => Number(r.amount) < 0);
  const total = exp.reduce((s,r)=>s+Math.abs(Number(r.amount)),0);
  const map = new Map();
  exp.forEach(r => map.set(r.category, (map.get(r.category)||0) + Math.abs(Number(r.amount))));
  const rows = [...map.entries()].map(([category, expense]) => ({{category, expense, pct: total>0 ? expense/total*100 : 0}})).sort((a,b)=>b.expense-a.expense);

  const t = document.getElementById('catTable');
  t.innerHTML = `<thead><tr><th>类别</th><th class="amt">金额 (€)</th><th class="amt">占比</th></tr></thead><tbody>${{rows.map(r => {{
    const cell = `<a href="#" class="cat-link" data-cat="${{r.category}}">${{r.category}}</a>`;
    return `<tr><td>${{cell}}</td><td class="amt">${{euro(r.expense)}}</td><td class="amt">${{r.pct.toFixed(1)}}%</td></tr>`;
  }}).join('')}}</tbody>`;

  t.querySelectorAll('.cat-link').forEach(a => a.addEventListener('click', (e) => {{
    e.preventDefault();
    const cat = a.dataset.cat || '';
    document.getElementById('categoryFilter').value = cat;
    document.querySelector('[data-tab="tx"]').click();
    page = 1;
    renderTx();
  }}));
}}

function renderSubTable() {{
  const t = document.getElementById('subTable');
  const rows = DATA.subscriptions || [];
  const memory = loadStoreJSON('subscription_decisions', {{}});
  const accepted = candidateRows
    .map(r => ({{...r, decision: memory[r.signature + '|' + r.amount] || r.decision || '待判断'}}))
    .filter(r => r.decision === '是订阅')
    .map(r => ({{
      signature: r.signature,
      active: true,
      avg_amount: Number(r.amount || 0),
      last_seen_month: (r.months && r.months.length) ? r.months[r.months.length-1] : '',
      canceled_month: ''
    }}));
  const mergedMap = new Map();
  [...rows, ...accepted].forEach(r => mergedMap.set(r.signature, r));
  const mergedRows = [...mergedMap.values()];
  t.innerHTML = `<thead><tr><th>签名</th><th>激活</th><th class="amt">月均金额</th><th>最近出现</th><th>取消月份</th></tr></thead><tbody>${{mergedRows.map(r => `<tr><td>${{r.signature}}</td><td>${{r.active?tr('yes'):tr('no')}}</td><td class="amt">${{euro(r.avg_amount||0)}}</td><td>${{r.last_seen_month||''}}</td><td>${{r.canceled_month||''}}</td></tr>`).join('')}}</tbody>`;

  const alerts = mergedRows.filter(r => r.missing_in_latest);
  const alertBox = document.getElementById('subAlerts');
  if (alerts.length) {{
    alertBox.innerHTML = `<div style="border:1px solid #f59e0b;background:#fff7ed;color:#9a3412;padding:8px;border-radius:8px">
      <div>${{tr('alert_missing')}}</div>
      <div style="margin-top:4px">${{alerts.map(a => `<div>• ${{a.signature}} (${{a.latest_month}})</div>`).join('')}}</div>
    </div>`;
  }} else {{
    alertBox.innerHTML = `<div style="border:1px solid #86efac;background:#f0fdf4;color:#166534;padding:8px;border-radius:8px">${{tr('no_alert')}}</div>`;
  }}

  candidateRows = candidateRows.map(r => ({{...r, decision: memory[r.signature + '|' + r.amount] || r.decision || '待判断'}}));
  const visibleCandidates = candidateRows.filter(r => r.decision !== '非订阅');
  const ct = document.getElementById('candTable');
  ct.innerHTML = `<thead><tr><th>签名</th><th>收款方</th><th>用途</th><th class="amt">金额 (€)</th><th>出现月份</th><th>判断</th></tr></thead><tbody>${{visibleCandidates.map((r) => `
    <tr>
      <td>${{r.signature}}</td>
      <td>${{r.payee || ''}}</td>
      <td class="purpose-cell" title="${{(r.purpose||'').replace(/"/g,'&quot;')}}">${{(r.purpose||'').slice(0,72)}}${{(r.purpose||'').length>72?'…':''}}</td>
      <td class="amt">${{euro(r.amount)}}</td>
      <td>${{(r.months||[]).join(', ')}}</td>
      <td>
        <select class="sub-decision" data-key="${{r.signature + '|' + r.amount}}">
          <option value="待判断" ${{r.decision==='待判断'?'selected':''}}>${{tr('pending')}}</option>
          <option value="是订阅" ${{r.decision==='是订阅'?'selected':''}}>${{tr('is_sub')}}</option>
          <option value="非订阅" ${{r.decision==='非订阅'?'selected':''}}>${{tr('not_sub')}}</option>
        </select>
      </td>
    </tr>
  `).join('')}}</tbody>`;

  ct.querySelectorAll('.sub-decision').forEach(sel => sel.addEventListener('change', (e) => {{
    const key = e.target.dataset.key;
    const found = candidateRows.find(x => (x.signature + '|' + x.amount) === key);
    if (!found) return;
    found.decision = e.target.value;
    memory[key] = e.target.value;
    storeSet(storeKey('subscription_decisions'), JSON.stringify(memory));
    renderSubTable();
  }}));
}}

function exportEdits() {{
  const content = JSON.stringify({{edited_categories: txRows.map(r => ({{date:r.date,payee:r.payee,purpose:r.purpose,amount:r.amount,category:r.category}}))}}, null, 2);
  const blob = new Blob([content], {{type:'application/json'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'category_edits.json';
  a.click();
  URL.revokeObjectURL(a.href);
}}

function exportSubDecisions() {{
  const content = JSON.stringify({{subscription_decisions: candidateRows}}, null, 2);
  const blob = new Blob([content], {{type:'application/json'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'subscription_decisions.json';
  a.click();
  URL.revokeObjectURL(a.href);
}}

loadSavedCategoryEdits();
rebuildAllCategories();
initTabs();
setupFilters();
setupLanguage();
renderTx();
renderCategoryTable();
renderSubTable();
setKPI();
renderTopExpense();
drawCharts();
</script>
</body>
</html>
"""
    target = out_dir / "index.html"
    target.write_text(html_template, encoding="utf-8")
    return target


def write_safe_html(out_dir: Path, report_data: Dict, subscriptions: List[Dict]) -> Path:
    def _num(v: object, default: float = 0.0) -> float:
        try:
            if v is None:
                return default
            if isinstance(v, str) and not v.strip():
                return default
            return float(v)
        except Exception:
            return default

    tx_rows = "".join(
        [
            f"<tr><td>{html.escape(str(r.get('date','')))}</td><td>{html.escape(str(r.get('payee','')))}</td><td>{html.escape(str(r.get('purpose','')))}</td><td>{html.escape(str(r.get('category','')))}</td><td style='text-align:right'>{_num(r.get('amount')):.2f}</td></tr>"
            for r in report_data.get("transactions", [])
        ]
    )
    cat_rows = "".join(
        [
            f"<tr><td>{html.escape(str(r.get('category','')))}</td><td style='text-align:right'>{_num(r.get('expense')):.2f}</td><td style='text-align:right'>{_num(r.get('pct')):.1f}%</td></tr>"
            for r in report_data.get("categories", [])
        ]
    )
    sub_rows = "".join(
        [
            f"<tr><td>{html.escape(str(r.get('signature','')))}</td><td>{'Yes' if bool(r.get('active',True)) else 'No'}</td><td style='text-align:right'>{_num(r.get('avg_amount')):.2f}</td><td>{html.escape(str(r.get('last_seen_month','')))}</td><td>{html.escape(str(r.get('canceled_month','')))}</td></tr>"
            for r in subscriptions
        ]
    )
    kpi = report_data.get("kpi", {})
    safe_html = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Finance Report</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;padding:16px;background:#f5f7fb}}.card{{background:#fff;border:1px solid #dbe3ef;border-radius:8px;padding:12px;margin-bottom:12px}}table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{border-bottom:1px solid #edf1f7;padding:6px;text-align:left}}</style></head>
<body><div class="card"><h2>Finance Report (Safe Mode)</h2><div>Total Income: {_num(kpi.get('total_income')):.2f} EUR | Total Expense: {_num(kpi.get('total_expense')):.2f} EUR | Net: {_num(kpi.get('net')):.2f} EUR | Savings: {_num(kpi.get('savings_rate')):.1f}%</div></div>
<div class="card"><h3>Category Summary</h3><table><thead><tr><th>Category</th><th>Expense</th><th>Share</th></tr></thead><tbody>{cat_rows}</tbody></table></div>
<div class="card"><h3>Transactions</h3><table><thead><tr><th>Date</th><th>Payee</th><th>Purpose</th><th>Category</th><th>Amount</th></tr></thead><tbody>{tx_rows}</tbody></table></div>
<div class="card"><h3>Subscriptions</h3><table><thead><tr><th>Signature</th><th>Active</th><th>Avg</th><th>Last Seen</th><th>Canceled</th></tr></thead><tbody>{sub_rows}</tbody></table></div></body></html>"""
    target = out_dir / "index.html"
    target.write_text(safe_html, encoding="utf-8")
    return target


def main() -> None:
    args = parse_args()
    out_dir = Path(args.out_dir)
    state_file = Path(args.state_file)
    csv_store_dir = Path(args.csv_store_dir)

    csv_files = collect_csv_inputs(args.csv, csv_store_dir, save_input_csv=args.save_input_csv)
    if not csv_files:
        raise ValueError(f"No CSV found. Upload with --csv or place files in {csv_store_dir.resolve()}")

    rows = []
    for csv_path in csv_files:
        raw = load_csv(Path(csv_path))
        norm = normalize_columns(raw)
        norm["date"] = parse_date(norm["date_raw"])
        norm["amount"] = norm["amount_raw"].apply(parse_amount)
        if looks_like_running_balance(norm["amount"]):
            norm["amount"] = balance_to_transaction_amount(norm["amount"], norm["date"])
        norm = norm.dropna(subset=["date"])
        rows.append(norm[["date", "amount", "payee", "purpose"]])

    frame = pd.concat(rows, ignore_index=True)
    used_months = sorted(frame["date"].dt.to_period("M").astype(str).dropna().unique().tolist())
    used_files = [str(p.resolve()) for p in csv_files]

    state = (
        {"subscriptions": {}, "purpose_memory": {}, "payee_memory": {}, "web_memory": {}, "seen_tx_keys": []}
        if args.reset_state
        else load_state(state_file)
    )
    frame["tx_key"] = frame.apply(
        lambda r: transaction_signature(r["date"], float(r["amount"]), str(r.get("payee", "")), str(r["purpose"])),
        axis=1,
    )
    seen_keys = set(str(x) for x in state.get("seen_tx_keys", []))
    frame["is_new_tx"] = ~frame["tx_key"].isin(seen_keys)
    new_rows = frame[frame["is_new_tx"]].copy()
    new_expense_rows = new_rows[pd.to_numeric(new_rows["amount"], errors="coerce") < 0].copy()
    build_online_payee_memory(new_expense_rows, state, enabled=args.web_lookup)
    frame = categorize_purposes(frame, state)
    frame = confirm_all_transactions(frame, state, interactive=args.interactive)
    merged_seen = seen_keys.union(set(frame["tx_key"].astype(str).tolist()))
    state["seen_tx_keys"] = sorted(merged_seen)
    report_data = build_report(frame, out_dir)

    notes = run_subscription_survey(frame, state, interactive=args.interactive)
    save_state(state_file, state)

    (out_dir / "subscription_survey_log.txt").write_text("\n".join(notes), encoding="utf-8")
    latest_month = frame["date"].dt.to_period("M").astype(str).max() if not frame.empty else ""
    latest_sig_set = set(
        frame[frame["date"].dt.to_period("M").astype(str) == latest_month]["purpose"].apply(merchant_signature).tolist()
    )
    subscription_rows = [
        {
            "signature": k,
            "active": v.get("active", True),
            "avg_amount": v.get("avg_amount", 0),
            "last_seen_month": v.get("last_seen_month", ""),
            "canceled_month": v.get("canceled_month", ""),
            "latest_month": latest_month,
            "missing_in_latest": bool(v.get("active", True) and latest_month and k not in latest_sig_set),
        }
        for k, v in state.get("subscriptions", {}).items()
    ]
    (out_dir / "subscription_status.json").write_text(
        json.dumps(subscription_rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    try:
        dashboard = write_dashboard_html(out_dir, report_data, subscription_rows)
    except Exception:
        dashboard = write_safe_html(out_dir, report_data, subscription_rows)
    build_info = {
        "html": str(dashboard.resolve()),
        "months": used_months,
        "csv_files": used_files,
    }
    (out_dir / "build_info.json").write_text(json.dumps(build_info, ensure_ascii=False, indent=2), encoding="utf-8")
    print(str(dashboard.resolve()))


if __name__ == "__main__":
    main()
