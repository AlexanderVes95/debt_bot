"""Точный расчёт планов погашения долгов (без участия ИИ)."""
import html
import re
from dataclasses import dataclass
from datetime import date

from storage import today_msk

MAX_MONTHS = 600  # 50 лет — дальше считаем, что долг не погасится
EPS = 0.005
NBSP = "\u00a0"

MONTHS_RU = [
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
]

_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)(к|k|тыс|млн)?$")


def parse_number(text: str) -> float | None:
    """Понимает: 150000, 150 000, 150к, 1,5 млн, 24.5%, 3000 руб."""
    t = text.lower()
    for junk in ("₽", "%", "руб.", "руб", "р."):
        t = t.replace(junk, "")
    t = re.sub(r"\s+", "", t).replace(",", ".")
    m = _NUM_RE.match(t)
    if not m:
        return None
    value = float(m.group(1))
    suffix = m.group(2)
    if suffix in ("к", "k", "тыс"):
        value *= 1_000
    elif suffix == "млн":
        value *= 1_000_000
    return value


def fmt_money(value: float) -> str:
    return f"{round(value):,}".replace(",", NBSP) + f"{NBSP}₽"


def fmt_duration(months: int) -> str:
    years, rest = divmod(months, 12)
    if years and rest:
        return f"{years} г. {rest} мес."
    if years:
        return f"{years} г."
    return f"{rest} мес."


def add_months(start: date, months: int) -> date:
    y = start.year + (start.month - 1 + months) // 12
    m = (start.month - 1 + months) % 12 + 1
    return date(y, m, 1)


def fmt_date(months: int) -> str:
    d = add_months(today_msk(), months)
    return f"{MONTHS_RU[d.month - 1]} {d.year}"


@dataclass
class PlanResult:
    months: int | None  # None — не погашается за MAX_MONTHS
    total_interest: float
    total_paid: float
    payoff: list  # [(имя, месяц погашения)] в порядке закрытия


def _avalanche(d):  # сначала самая высокая ставка
    return (-d["rate"], d["balance"])


def _snowball(d):  # сначала самый маленький долг
    return (d["balance"], -d["rate"])


def simulate(debts: list[dict], budget: float, key=None, rollover: bool = True) -> PlanResult:
    items = [
        {
            "name": d["name"],
            "balance": float(d["balance"]),
            "rate": float(d["rate"]) / 1200.0,  # годовая % -> месячная доля
            "min": float(d["min_payment"]),
            "done": False,
        }
        for d in debts
    ]
    if key:
        items.sort(key=key)

    total_interest = 0.0
    total_paid = 0.0
    payoff = []
    month = 0

    while month < MAX_MONTHS and any(not i["done"] for i in items):
        month += 1

        # 1) начисляем проценты
        for i in items:
            if not i["done"]:
                interest = i["balance"] * i["rate"]
                i["balance"] += interest
                total_interest += interest

        # 2) минимальные платежи
        left = budget
        for i in items:
            if i["done"]:
                continue
            pay = min(i["min"], i["balance"], left)
            i["balance"] -= pay
            left -= pay
            total_paid += pay

        # 3) остаток бюджета — на приоритетный долг (освободившиеся платежи тоже попадают сюда)
        if rollover:
            for i in items:
                if i["done"] or i["balance"] <= EPS or left <= EPS:
                    continue
                pay = min(left, i["balance"])
                i["balance"] -= pay
                left -= pay
                total_paid += pay

        for i in items:
            if not i["done"] and i["balance"] <= EPS:
                i["done"] = True
                i["balance"] = 0.0
                payoff.append((i["name"], month))

    finished = all(i["done"] for i in items)
    return PlanResult(month if finished else None, total_interest, total_paid, payoff)


def _section(title: str, res: PlanResult) -> str:
    if res.months is None:
        return f"{title}\n• Не получается погасить за 50 лет — увеличьте бюджет."
    order = "; ".join(
        f"{n}) {html.escape(name)} — {fmt_duration(m)}" for n, (name, m) in enumerate(res.payoff, 1)
    )
    return (
        f"{title}\n"
        f"• Свобода от долгов: {fmt_date(res.months)} ({fmt_duration(res.months)})\n"
        f"• Переплата по процентам: {fmt_money(res.total_interest)}\n"
        f"• Порядок: {order}"
    )


def build_report(debts: list[dict], budget: float):
    """Возвращает (html_текст, краткая_сводка_для_ИИ | None)."""
    total_min = sum(d["min_payment"] for d in debts)
    total_debt = sum(d["balance"] for d in debts)

    if budget + 0.5 < total_min:
        text = (
            f"⚠️ Бюджет {fmt_money(budget)} меньше суммы минимальных платежей ({fmt_money(total_min)}). "
            "Так вы будете копить просрочки.\n\n"
            "Увеличьте бюджет или обратитесь в банк с просьбой о реструктуризации."
        )
        return text, None

    aval = simulate(debts, budget, _avalanche)
    snow = simulate(debts, budget, _snowball)
    base = simulate(debts, total_min, None, rollover=False)

    if aval.months is None and snow.months is None:
        text = (
            "⚠️ При таком бюджете долги не погашаются за 50 лет: платежи не покрывают проценты. "
            "Увеличьте бюджет и рассчитайте снова."
        )
        return text, None

    candidates = [(r, n) for r, n in ((aval, "лавина"), (snow, "снежный ком")) if r.months is not None]
    best, best_name = min(candidates, key=lambda x: x[0].total_interest)

    blocks = [
        f"📊 <b>План выхода из долгов</b>\n"
        f"Долгов: {len(debts)} на сумму {fmt_money(total_debt)}\n"
        f"Бюджет на погашение: {fmt_money(budget)}/мес.",
        _section("🏔 <b>Лавина</b> (сначала самая высокая ставка)", aval),
        _section("⛄ <b>Снежный ком</b> (сначала самый маленький долг)", snow),
    ]

    if aval.months is not None and snow.months is not None:
        diff = abs(aval.total_interest - snow.total_interest)
        if diff < 100:
            blocks.append(
                "✅ Способы почти равны по переплате. Выберите тот, что мотивирует больше: "
                "снежный ком даёт быстрые победы."
            )
        else:
            blocks.append(f"✅ Рекомендую: {best_name} — она дешевле на {fmt_money(diff)}.")

    if base.months is None:
        blocks.append("🐌 <b>Только минимальные платежи</b>\n• Долги не погасятся: платежи не покрывают проценты.")
    else:
        saved = base.total_interest - best.total_interest
        extra = base.months - best.months
        line = (
            "🐌 <b>Только минимальные платежи</b>\n"
            f"• Свобода от долгов: {fmt_date(base.months)} ({fmt_duration(base.months)})\n"
            f"• Переплата по процентам: {fmt_money(base.total_interest)}"
        )
        if saved > 0 and extra > 0:
            line += f"\n💡 Ваш план экономит {fmt_money(saved)} и ускоряет выход из долгов на {fmt_duration(extra)}"
        blocks.append(line)

    blocks.append("<i>Расчёт ориентировочный: не учитывает комиссии, страховки и изменение ставок.</i>")

    summary = (
        f"Долгов: {len(debts)}, общая сумма {fmt_money(total_debt)}, бюджет {fmt_money(budget)}/мес.\n"
        f"Лучший способ: {best_name}. Свобода от долгов через {fmt_duration(best.months)}, "
        f"переплата {fmt_money(best.total_interest)}.\n"
        + (
            f"При минимальных платежах: {fmt_duration(base.months)}, переплата {fmt_money(base.total_interest)}.\n"
            if base.months is not None
            else "При минимальных платежах долги не погашаются.\n"
        )
        + "Долги: "
        + "; ".join(
            f"{d['name']} — {fmt_money(d['balance'])}, {d['rate']:g}%, мин. {fmt_money(d['min_payment'])}"
            for d in debts
        )
    )
    return "\n\n".join(blocks), summary
