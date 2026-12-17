"""Pure nutrition & deterministic prediabetes glucose-spike alert rules."""

from app.models import SpikeRisk, TrafficLight


def compute_net_carbs(carbs_g: float, fiber_g: float) -> float:
    """Return net carbohydrates (never negative), rounded to 1 decimal."""
    return round(max(0.0, carbs_g - fiber_g), 1)


def compute_glycemic_load(net_carbs_g: float, glycemic_index: float) -> float:
    """Calculate estimated glycemic load: (GI * net_carbs) / 100."""
    return round((glycemic_index * net_carbs_g) / 100.0, 1)


def evaluate_traffic_light(value: float, limit: float) -> TrafficLight:
    """Classify consumption against a threshold: <75% green, 75-100% yellow, >100% red."""
    if limit <= 0:
        return "red"
    ratio = value / limit
    if ratio < 0.75:
        return "green"
    if ratio <= 1.0:
        return "yellow"
    return "red"


def evaluate_spike_alert(
    net_carbs_g: float,
    glycemic_index: float,
    glycemic_load: float,
    meal_carb_limit_g: float,
    remaining_daily_carbs_g: float,
    high_gi_threshold: float = 70.0,
) -> tuple[TrafficLight, SpikeRisk, str]:
    """Return (traffic_light, spike_risk, alert_message) for prediabetes glucose control."""
    exceeds_meal = net_carbs_g > meal_carb_limit_g
    exceeds_daily = net_carbs_g > remaining_daily_carbs_g
    high_gi_spike = glycemic_index >= high_gi_threshold and net_carbs_g >= 20.0
    high_gl = glycemic_load >= 20.0

    if exceeds_daily:
        return (
            "red",
            "high",
            f"Te pasarías de tu límite diario de hidratos (te quedan {remaining_daily_carbs_g} g y esta comida aporta {net_carbs_g} g netos, IG {glycemic_index:.0f}).",
        )
    if high_gi_spike or high_gl or exceeds_meal:
        reasons = []
        if glycemic_index >= high_gi_threshold:
            reasons.append(f"IG alto ({glycemic_index:.0f})")
        if high_gl:
            reasons.append(f"carga glucémica alta ({glycemic_load})")
        if exceeds_meal:
            reasons.append(f"supera los {meal_carb_limit_g:.0f} g netos por comida")
        detail = ", ".join(reasons)
        return (
            "red",
            "high",
            f"Toque de atención: riesgo alto de pico de azúcar ({detail}). Considera reducir la porción o acompañarlo de fibra/proteína.",
        )
    if glycemic_load >= 11.0 or net_carbs_g >= meal_carb_limit_g * 0.75:
        return (
            "yellow",
            "moderate",
            f"Impacto glucémico moderado (CG {glycemic_load}, IG {glycemic_index:.0f}). Vas cerca del límite por comida; vigila el resto del día.",
        )
    return (
        "green",
        "low",
        f"Buena elección: impacto glucémico bajo (netos {net_carbs_g} g, IG {glycemic_index:.0f}, CG {glycemic_load}).",
    )
