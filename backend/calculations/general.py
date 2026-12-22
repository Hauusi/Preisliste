"""Allgemeine Rundungsregel für alle Hersteller:

- EK: kaufmännisch auf 2 Nachkommastellen
- VK: auf 1 Nachkommastelle aufrunden (vorher auf Cent, damit Rechenreste wie 28,000000001 nicht 10 Cent kosten)

Die gespeicherten Regelversionen bleiben unverändert; die Rundung wird beim Rechnen angewendet.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from backend.calculations.engine import RoundEndingStep, RoundStep, RuleDefinition

CENT = Decimal("0.01")
VK_STEP = Decimal("0.1")


def round_ek(value: Decimal | None) -> Decimal | None:
    return None if value is None else value.quantize(CENT, rounding=ROUND_HALF_UP)


def _fits(step) -> bool:
    """Rundet der Schritt selbst schon auf und auf höchstens eine Nachkommastelle (z. B. auf ,90)?"""
    if isinstance(step, RoundStep):
        return step.mode == "UP" and step.increment % VK_STEP == 0
    return step.direction == "UP" and step.ending % VK_STEP == 0 and step.period % VK_STEP == 0


def vk_rule(rule: RuleDefinition) -> RuleDefinition:
    """Regel für einen VK: abschließende Rundung durch „auf 1 Nachkommastelle aufrunden“ ersetzen.
    Eigene Rundungen, die dazu passen (aufrunden auf ,90 oder volle Euro), bleiben."""
    steps = list(rule.steps)
    while steps and isinstance(steps[-1], (RoundStep, RoundEndingStep)) and not _fits(steps[-1]):
        steps.pop()
    r = rule.rounding
    if not (steps and isinstance(steps[-1], (RoundStep, RoundEndingStep))):
        if r.timing == "END" or r.places > 2:
            steps.append(RoundStep(type="round", increment=CENT, label="auf Cent"))
        steps.append(RoundStep(type="round", increment=VK_STEP, mode="UP", label="VK auf 1 Nachkommastelle aufrunden"))
    return rule.model_copy(update={"steps": steps, "rounding": r.model_copy(update={"places": max(r.places, 2)})})


def effective_rule(rule: RuleDefinition) -> RuleDefinition:
    """Außerhalb des Jahresabgleichs: nur Regeln ab EK ergeben einen VK, andere (z. B. Liste − Rabatt) bleiben."""
    return vk_rule(rule) if rule.start_price == "EK" else rule
