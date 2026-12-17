from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from painradar.config import Profiles, SalesFilters, Settings


def test_perfiles_cargan_los_tres_verticales(profiles: Profiles) -> None:
    assert [v.id for v in profiles.verticales] == ["datos", "automatizacion", "backend"]
    assert profiles.sales.filtros.presupuesto_min_usd == 100
    assert profiles.contrib.filtros.solo_sin_responder is True
    assert "stackoverflow" in profiles.contrib.stackexchange.sites


def test_match_vertical_elige_el_de_mas_coincidencias(profiles: Profiles) -> None:
    vertical = profiles.match_vertical(
        "Migración de SQL Server a Postgres con ETL", "necesito un data pipeline"
    )
    assert vertical is not None
    assert vertical.id == "datos"


def test_match_vertical_devuelve_none_si_no_es_lo_mio(profiles: Profiles) -> None:
    assert profiles.match_vertical("Diseño de logo para cafetería") is None


def test_base_url_cambia_con_el_entorno() -> None:
    prod = Settings(_env_file=None, freelancer_env="prod")  # type: ignore[call-arg]
    sandbox = Settings(_env_file=None, freelancer_env="sandbox")  # type: ignore[call-arg]

    assert prod.freelancer_base_url == "https://www.freelancer.com/api"
    assert "sandbox" in sandbox.freelancer_base_url


def test_conversion_divisas_a_usd(profiles: Profiles) -> None:
    assert round(profiles.sales.filtros.to_usd(500.0, "INR"), 2) == 6.0
    assert round(profiles.sales.filtros.to_usd(100.0, "eur"), 2) == 108.0
    assert profiles.sales.filtros.to_usd(250.0, None) == 250.0
    assert profiles.sales.filtros.to_usd(250.0, "XYZ") == 250.0


def test_rechaza_tasas_no_finitas_y_horas_fuera_de_rango() -> None:
    with pytest.raises(ValidationError):
        SalesFilters(tasas_usd={"EUR": math.inf})
    with pytest.raises(ValidationError):
        SalesFilters(tasas_usd={"EUR": 0.0})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, weekly_report_hour_utc=24)  # type: ignore[call-arg]
