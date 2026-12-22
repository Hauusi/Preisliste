"""Allgemeine Regel: EK kaufmännisch auf 2 Nachkommastellen, VK auf 1 Nachkommastelle aufrunden – für alle Hersteller."""

from decimal import Decimal as D

import pytest

from backend.calculations.engine import PriceInput, RuleDefinition, calculate
from backend.calculations.general import effective_rule, round_ek, vk_rule
from backend.calculations.verify import recalc
from tests.test_dubletten import _start
from tests.test_price_update import _import, _items, _ours, _setup

UP10 = {"type": "round", "increment": "0.10", "mode": "UP"}


def _vk(ek, factor, *steps, **rounding):
    rule = vk_rule(RuleDefinition.model_validate({
        "start_price": "EK", "rounding": rounding, "steps": [{"type": "multiply", "factor": factor}, *steps]}))
    res = calculate(rule, [PriceInput("EK", D(ek), "EUR")]).result
    assert recalc(rule, D(ek))[0] == res  # Gegenrechnung rundet gleich
    return res


@pytest.mark.parametrize("value, want", [("3.125", "3.13"), ("3.1249", "3.12"), ("3.1", "3.10"), ("7", "7.00")])
def test_ek_kaufmaennisch(value, want):
    assert round_ek(D(value)) == D(want)


def test_vk_wird_immer_auf_eine_stelle_aufgerundet():
    assert _vk("3.12", "2.8") == D("8.80")  # 8,736
    assert _vk("3.02", "2.9") == D("8.80")  # 8,758
    assert _vk("4.05", "2") == D("8.10") and _vk("4.01", "2") == D("8.10")  # 8,10 bleibt, 8,02 -> 8,10
    assert _vk("10", "2.8000000000000003") == D("28.00")  # Rechenrest aus Excel kostet keine 10 Cent
    # alte Einstellungen, die nicht zur Regel passen, wirken nicht mehr
    assert _vk("4.01", "2", {"type": "round", "increment": "0.10", "mode": "HALF_UP"}) == D("8.10")
    assert _vk("4.01", "2", {"type": "round", "increment": "1", "mode": "HALF_UP"}) == D("8.10")
    assert _vk("4.01", "2", {"type": "round_ending", "ending": "0.99"}) == D("8.10")
    # passende Einstellungen bleiben
    assert _vk("4.01", "2", UP10) == D("8.10")
    assert _vk("4.01", "2", {"type": "round_ending", "ending": "0.90"}) == D("8.90")
    # Rundung nur am Ende bzw. auf ganze Euro in der Regel
    assert _vk("3.12", "2.8", timing="END") == D("8.80") and _vk("4.15", "2", places=0) == D("8.30")


def test_regeln_ab_listenpreis_bleiben_ausserhalb_des_abgleichs():
    rule = RuleDefinition.model_validate({"start_price": "LISTE", "steps": [{"type": "discount", "percent": "33"}]})
    assert effective_rule(rule) is rule


def test_abgleich_mit_alter_cent_regel(admin_client, tmp_path, app):
    c = admin_client
    _setup(c, factor="2.8")  # Regel ohne VK-Rundung, wie bei Herstellern von früher
    _ours(c, app, tmp_path, 1, [["A", "a", "3,10", "8,70"], ["WEG", "w", "3,125", "8,75"]])
    _import(c, app, tmp_path, "h", [["Artikelnummer", "Bezeichnung", "EK"], ["A", "a", "3,1249"]], 1, "HERSTELLER")
    url = _start(c)
    _, items = _items()
    a, weg = items["A"], items["WEG"]
    assert (a.final_ek, a.final_vk, a.check_ok) == (D("3.12"), D("8.80"), True)
    assert "= 3,12 EUR" in a.ek_text
    assert (weg.final_ek, weg.final_vk) == (D("3.13"), D("8.75"))  # alter VK bleibt unverändert
    c.post(f"{url}/positionen/{weg.id}", data={"csrf_token": c.csrf, "action": "loesung", "loesung": "preis",
                                                "ek": "3,125"})
    weg = _items()[1]["WEG"]
    assert (weg.final_ek, weg.final_vk) == (D("3.13"), D("8.80"))  # 8,764
    page = c.get("/hersteller/1").text
    assert "auf 10 Cent (aufrunden)" in page and "auf ,90 (aufrunden)" in page and "auf ,99" not in page
