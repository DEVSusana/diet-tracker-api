"""Pure nutrition & prediabetes traffic-light calculations."""

from app.models import TrafficLight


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
