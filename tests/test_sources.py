"""
Test per sources.py — loader ACB-based e SO-direct.

Contratto: i loader ACB producono dict/list strutturati da topic_index.json
  e workspace_triage.json. I fallback su dict/list vuoti quando fetch fallisce.
  I loader SO diretti mantengono il comportamento legacy.
"""

import copy
import json
from unittest.mock import patch

import pytest
from lab_connectors.http import HttpResult
from lab_connectors.testing import fake_response

from sources import (
    _fetch_json,
    _fetch_yaml,
    de_slug,
    load_analyses,
    load_catalog,
    load_catalog_signals,
    load_datasets_by_source,
    load_explorer_datasets,
    load_operational_topics,
    load_radar,
    load_signals,
    load_source_health,
    load_sources_registry,
    load_usage,
)

# ── Mock data ─────────────────────────────────────────────────────────────────

_MOCK_TOPIC_INDEX = {
    "schema_version": 4,
    "generated_at": "2026-08-27T10:00:00",
    "repos": {
        "dataciviclab": {
            "description": "Hub",
            "url": "https://github.com/dataciviclab/dataciviclab",
        },
        "dataset-incubator": {
            "description": "Incubation",
            "url": "https://github.com/dataciviclab/dataset-incubator",
        },
    },
    "datasets": {
        "Agenzia delle Entrate": [
            {
                "slug": "ade_cinque_per_mille",
                "name": "5x1000",
                "period": {"start": 2023, "end": 2025},
                "published": True,
                "last_run": {"at": "2026-11-01T00:00:00Z", "year": 2025, "status": "SUCCESS"},
            },
        ],
        "ANAC": [
            {
                "slug": "anac_bandi_gara",
                "name": "Bandi gara",
                "period": {"start": 2015, "end": 2024},
                "published": True,
                "last_run": {"at": "2026-11-02T00:00:00Z", "year": 2024, "status": "SUCCESS"},
            },
            {
                "slug": "anac_smartcig",
                "name": "SmartCIG",
                "period": {"start": 2020, "end": 2024},
                "published": False,
                "last_run": {"at": "2026-11-03T00:00:00Z", "year": 2024, "status": "SUCCESS"},
            },
        ],
    },
    "checks": [
        {
            "repo": "appalti-pubblici",
            "id": "anac_smartcig",
            "status": "warn",
            "detail": "nessun mart",
            "action": "aggiungere mart SQL per completare il dataset",
        }
    ],
    "explorer_themes": [
        {
            "slug": "finanza-pubblica",
            "name": "Finanza pubblica",
            "datasets": ["ade_cinque_per_mille"],
        },
    ],
    "analyses": [
        {
            "slug": "cinque-per-mille",
            "name": "5x1000",
            "datasets": ["ade_cinque_per_mille"],
            "status": "active",
        },
    ],
    "analyses_by_dataset": {"ade_cinque_per_mille": ["cinque-per-mille"]},
    "operational_topics": {
        "pipeline": {
            "summary": "Ciclo di vita del dato",
            "repos": ["toolkit"],
            "next": "Flusso completo run + push GCS",
        },
    },
}

_MOCK_WORKSPACE_TRIAGE = {
    "generated_at": "2026-08-27T10:00:00",
    "repos": ["dataciviclab", "dataset-incubator"],
    "radar": {
        "available": True,
        "probe_date": "2026-08-26",
        "sources_total": 36,
        "green": 34,
        "yellow": 1,
        "red": 1,
        "persistent_red": 1,
        "sources": [
            {
                "id": "istat_sdmx",
                "status": "GREEN",
                "protocol": "sdmx",
                "http_code": "200",
                "note": "",
                "red_streak": 0,
            },
            {
                "id": "ispra_linked_data",
                "status": "RED",
                "protocol": "sparql",
                "http_code": "-",
                "note": "Connection error",
                "red_streak": 14,
            },
        ],
        "unhealthy": [
            {
                "id": "ispra_linked_data",
                "status": "RED",
                "protocol": "sparql",
                "note": "Connection error",
                "red_streak": 14,
            },
        ],
    },
    "source_health": {
        "available": True,
        "captured_at": "2026-08-26",
        "sources_checked": 36,
        "regressions": [],
        "alerts": [],
    },
    "pipeline_state": {
        "available": True,
        "generated_at": "2026-08-16",
        "summary": {"total": 100, "by_status": {"ok": 100}},
        "actionable": [],
    },
    "registry_summary": [
        {
            "repo": "dataset-incubator",
            "datasets": 92,
            "marts": 149,
            "signals": 100,
            "source_repo": "dataciviclab/dataset-incubator",
            "updated_at": "2026-08-16",
            "signals_detail": [
                {
                    "id": "aci_prime",
                    "source_id": "aci",
                    "status": "ok",
                    "label": "ACI",
                    "detail": "ok",
                },
                {
                    "id": "ispra_ru",
                    "source_id": "ispra",
                    "status": "ok",
                    "label": "ISPRA",
                    "detail": "ok",
                },
            ],
        },
        {
            "repo": "eurostat",
            "datasets": 30,
            "marts": 90,
            "signals": 30,
            "source_repo": "dataciviclab/eurostat",
            "updated_at": "2026-08-16",
            "signals_detail": [],
        },
    ],
    "discussions": [
        {"title": "Test discussion", "number": 1, "repo": "dataciviclab", "category": "Domande"},
    ],
    "prs": [],
    "issues": [],
    "git_state": {},
    "warnings": [],
}


# ── Helpers ─────────────────────────────────────────────────────────────────


def _resp(data, status=200):
    return HttpResult(
        response=fake_response(status, json_data=data, text=json.dumps(data)),
        err=None,
    )


def _yaml_resp(text, status=200):
    return HttpResult(response=fake_response(status, text=text), err=None)


# ── _fetch_json ─────────────────────────────────────────────────────────────


@pytest.mark.contract
class TestFetchJson:
    URL = "https://example.com/data.json"

    def test_success(self):
        data = {"key": "value"}
        with patch("sources._HTTP.get", return_value=_resp(data)):
            assert _fetch_json(self.URL) == data

    def test_http_error(self):
        with patch("sources._HTTP.get", return_value=_resp({}, status=500)):
            with pytest.raises(Exception, match="HTTP 500"):
                _fetch_json(self.URL)

    def test_network_error(self):
        result = HttpResult(response=None, err=RuntimeError("connection refused"))
        with patch("sources._HTTP.get", return_value=result):
            with pytest.raises(RuntimeError, match="connection refused"):
                _fetch_json(self.URL)


def test_inventory_report_url_uses_public_lc_api():
    from lab_connectors.gcs import CLEAN_BUCKET, public_url

    import sources

    assert sources.INVENTORY_REPORT_URL == public_url(
        f"gs://{CLEAN_BUCKET}/catalog_inventory/catalog_inventory_report.json"
    )


# ── _fetch_yaml ─────────────────────────────────────────────────────────────


@pytest.mark.contract
class TestFetchYaml:
    URL = "https://example.com/data.yaml"

    def test_success(self):
        yaml_text = "key: value\nnested:\n  sub: 42\n"
        expected = {"key": "value", "nested": {"sub": 42}}
        with patch("sources._HTTP.get", return_value=_yaml_resp(yaml_text)):
            assert _fetch_yaml(self.URL) == expected

    def test_http_error(self):
        with patch("sources._HTTP.get", return_value=_yaml_resp("", status=503)):
            with pytest.raises(Exception, match="HTTP 503"):
                _fetch_yaml(self.URL)


# ── ACB-based loaders ──────────────────────────────────────────────────────


@pytest.mark.contract
class TestLoadCatalog:
    """Contratto: load_catalog() produce {datasets: [...]} da topic_index."""

    def test_flattens_datasets_from_topic_index(self):
        with patch("sources._fetch_json", return_value=_MOCK_TOPIC_INDEX):
            result = load_catalog()
        datasets = result["datasets"]
        assert len(datasets) == 3  # 1 ADE + 2 ANAC
        slugs = {ds["slug"] for ds in datasets}
        assert "ade_cinque_per_mille" in slugs
        assert "anac_bandi_gara" in slugs
        # 每个 dataset ha campo source
        for ds in datasets:
            assert "source" in ds

    def test_returns_empty_on_error(self):
        with patch("sources._fetch_json", side_effect=Exception("fail")):
            result = load_catalog()
        assert result == {"datasets": []}


@pytest.mark.contract
class TestLoadUsage:
    """Contratto: `usage` è ACB-owned, con fallback sui datasets."""

    def test_returns_usage_from_topic_index(self):
        topic = {
            **_MOCK_TOPIC_INDEX,
            "usage": {"ANAC": {"n_datasets": 2, "n_published": 1, "tracked": True}},
        }
        with patch("sources._fetch_json", return_value=topic):
            usage = load_usage()
        assert usage["ANAC"] == {"n_datasets": 2, "n_published": 1, "tracked": True}

    def test_falls_back_to_datasets_when_usage_missing(self):
        with patch("sources._fetch_json", return_value=_MOCK_TOPIC_INDEX):
            usage = load_usage()
        assert usage["ANAC"]["n_datasets"] == 2
        assert usage["Agenzia delle Entrate"]["n_datasets"] == 1
        assert usage["ANAC"]["tracked"] is False  # mock senza `sources`

    def test_fallback_includes_tracked_source_without_datasets(self):
        topic = {**_MOCK_TOPIC_INDEX, "sources": {"INPS": {"name": "INPS"}}}
        with patch("sources._fetch_json", return_value=topic):
            usage = load_usage()
        assert usage["INPS"] == {"n_datasets": 0, "n_published": 0, "tracked": True}


@pytest.mark.contract
class TestLoadDatasetsBySource:
    """Contratto: la lista dataset per fonte viene da topic_index.datasets."""

    def test_returns_grouped_datasets(self):
        with patch("sources._fetch_json", return_value=_MOCK_TOPIC_INDEX):
            data = load_datasets_by_source()
        assert len(data["ANAC"]) == 2
        assert data["ANAC"][0]["slug"] == "anac_bandi_gara"


@pytest.mark.contract
class TestLoadSignals:
    """Contratto: load_signals() deriva lo stato per dataset dal topic_index."""

    @staticmethod
    def _fetch(url):
        return _MOCK_TOPIC_INDEX if url.endswith("topic_index.json") else _MOCK_WORKSPACE_TRIAGE

    def test_builds_signals_from_topic_index(self):
        with patch("sources._fetch_json", side_effect=self._fetch):
            result = load_signals()
        signals = result["signals"]
        assert len(signals) == 3  # una voce per dataset del topic_index
        by_id = {s["id"]: s for s in signals}
        assert by_id["anac_bandi_gara"]["status"] == "ok"
        # il check aperto diventa lo stato del dataset
        assert by_id["anac_smartcig"]["status"] == "warn"
        assert by_id["anac_smartcig"]["detail"] == "nessun mart"
        # la freschezza viene da last_run
        assert by_id["anac_bandi_gara"]["run"]["year"] == 2024
        assert by_id["anac_bandi_gara"]["run"]["started_at"] == "2026-11-02T00:00:00Z"

    def test_includes_pipeline_state(self):
        with patch("sources._fetch_json", side_effect=self._fetch):
            result = load_signals()
        assert "pipeline_state" in result
        assert result["pipeline_state"]["summary"]["total"] == 100

    def test_merges_multiple_checks_per_dataset(self):
        """Più regole sullo stesso dataset: nessuna deve sparire."""
        topic = copy.deepcopy(_MOCK_TOPIC_INDEX)
        topic["checks"].append(
            {
                "repo": "appalti-pubblici",
                "id": "anac_smartcig",
                "rule": "missing_primary_key",
                "status": "error",
                "detail": "clean.validate.primary_key assente",
                "action": "dichiarare la chiave",
            }
        )

        def _fetch(url):
            return topic if url.endswith("topic_index.json") else _MOCK_WORKSPACE_TRIAGE

        with patch("sources._fetch_json", side_effect=_fetch):
            result = load_signals()
        signal = {s["id"]: s for s in result["signals"]}["anac_smartcig"]
        assert signal["status"] == "error"  # il più severo vince
        assert signal["check_count"] == 2
        assert len(signal["checks"]) == 2
        assert "nessun mart" in signal["detail"]
        assert "primary_key" in signal["detail"]


@pytest.mark.contract
class TestLoadRadar:
    """Contratto: load_radar() produce status_counts + sources da workspace_triage."""

    def test_transforms_radar_from_triage(self):
        with patch("sources._fetch_json", return_value=_MOCK_WORKSPACE_TRIAGE):
            result = load_radar()
        assert result["status_counts"] == {"GREEN": 34, "YELLOW": 1, "RED": 1}
        assert result["persistent_red"] == 1
        assert len(result["sources"]) == 2  # all sources (GREEN + RED)
        green = [s for s in result["sources"] if s["status"] == "GREEN"]
        red = [s for s in result["sources"] if s["status"] == "RED"]
        assert len(green) == 1
        assert len(red) == 1


@pytest.mark.contract
class TestLoadSourcesRegistry:
    """Contratto: load_sources_registry() legge da SO sources_registry.yaml."""

    def test_returns_per_source_registry(self):
        mock_data = {
            "istat_sdmx": {
                "protocol": "sdmx",
                "observation_mode": "api",
                "base_url": "https://...",
            },
            "ispra_ru": {
                "protocol": "sparql",
                "observation_mode": "endpoint",
                "base_url": "https://...",
            },
        }
        with patch("sources._fetch_yaml", return_value=mock_data):
            result = load_sources_registry()
        assert "istat_sdmx" in result
        assert result["istat_sdmx"]["protocol"] == "sdmx"

    def test_returns_empty_on_error(self):
        with patch("sources._fetch_yaml", side_effect=Exception("fail")):
            result = load_sources_registry()
        assert result == {}


@pytest.mark.contract
class TestLoadCatalogSignals:
    """Contratto: load_catalog_signals() legge da SO catalog_signals.json."""

    def test_returns_per_source_signals(self):
        mock_data = {
            "signals": [
                {
                    "source_id": "istat_sdmx",
                    "signal_type": "inventory",
                    "result": "stabile",
                    "metric_value": 100,
                },
            ]
        }
        with patch("sources._fetch_json", return_value=mock_data):
            result = load_catalog_signals()
        assert "signals" in result
        assert result["signals"][0]["source_id"] == "istat_sdmx"

    def test_returns_empty_on_error(self):
        with patch("sources._fetch_json", side_effect=Exception("fail")):
            result = load_catalog_signals()
        assert result == {}


@pytest.mark.contract
class TestLoadExplorerDatasets:
    """Contratto: load_explorer_datasets() estrae slug da explorer_themes."""

    def test_extracts_slugs(self):
        with patch("sources._fetch_json", return_value=_MOCK_TOPIC_INDEX):
            result = load_explorer_datasets()
        assert result == {"ade_cinque_per_mille"}

    def test_returns_empty_on_error(self):
        with patch("sources._fetch_json", side_effect=Exception("fail")):
            result = load_explorer_datasets()
        assert result == set()


@pytest.mark.contract
class TestLoadAnalyses:
    """Contratto: load_analyses() restituisce la lista analyses da topic_index."""

    def test_returns_analyses_list(self):
        with patch("sources._fetch_json", return_value=_MOCK_TOPIC_INDEX):
            result = load_analyses()
        assert len(result) == 1
        assert result[0]["slug"] == "cinque-per-mille"

    def test_returns_empty_on_error(self):
        with patch("sources._fetch_json", side_effect=Exception("fail")):
            assert load_analyses() == []


@pytest.mark.contract
class TestLoadOperationalTopics:
    """Contratto: load_operational_topics() restituisce il dict operational_topics."""

    def test_returns_topics(self):
        with patch("sources._fetch_json", return_value=_MOCK_TOPIC_INDEX):
            result = load_operational_topics()
        assert "pipeline" in result
        assert result["pipeline"]["repos"] == ["toolkit"]


@pytest.mark.contract
class TestLoadSourceHealth:
    """Contratto: load_source_health() restituisce regressions + alerts da triage."""

    def test_returns_health(self):
        with patch("sources._fetch_json", return_value=_MOCK_WORKSPACE_TRIAGE):
            result = load_source_health()
        assert result["available"] is True
        assert result["sources_checked"] == 36
        assert result["regressions"] == []


@pytest.mark.contract
class TestDeSlug:
    def test_known_mapping(self):
        assert de_slug("aifa_spesa_consumo") == "spesa-farmaceutica"

    def test_default_mapping(self):
        assert de_slug("ispra_ru_base") == "rifiuti-urbani"

    def test_generic_conversion(self):
        assert de_slug("some_dataset") == "some-dataset"

    def test_no_underscore(self):
        assert de_slug("nodash") == "nodash"

    def test_override_presenti_solo_nel_registry_condiviso(self):
        """Override che la vecchia mappa locale non aveva (link 404)."""
        assert de_slug("istat_housing_crowding") == "housing-crowding"
        assert de_slug("mit_incidentalita_mensile") == "mit-incidentalita"
        assert de_slug("popolazione_istat_comunale_2019_2025") == "popolazione-istat"


def test_signals_by_source_prefers_legacy_source_key():
    """`catalog_signals` usa `source`; `source_id` resta accettato per artifact vecchi."""
    from sources import signals_by_source

    mapped = signals_by_source(
        [
            {"source": "anac", "signal_type": "missing_data"},
            {"source_id": "inps", "signal_type": "inventory change"},
            {"signal_type": "no signal"},
        ]
    )

    assert set(mapped) == {"anac", "inps"}
    assert mapped["anac"]["signal_type"] == "missing_data"
    assert mapped["inps"]["signal_type"] == "inventory change"


def test_coverage_stats_new_artifacts():
    """Aggrega probed/total e reachable/probed dalle righe H5."""
    from sources import coverage_stats

    stats = coverage_stats(
        [
            {"groups_total": 100, "groups_probed": 5, "reachable": 5, "readiness_applicable": True},
            {"groups_total": 10, "groups_probed": 2, "reachable": 2, "readiness_applicable": False},
        ]
    )

    assert stats["groups_total"] == 110
    assert stats["groups_probed"] == 7
    assert stats["coverage_probed_pct"] == 6.4
    assert stats["reachability_pct"] == 100.0
    assert stats["readiness_applicable"] == 1
    assert stats["readiness_missing"] == 1


def test_coverage_stats_legacy_artifacts():
    """Senza groups_total la pagina deve usare il fallback legacy."""
    from sources import coverage_stats

    stats = coverage_stats([{"scored_items": 5, "inventory_items": 40}])
    assert stats["groups_total"] == 0
    assert stats["coverage_probed_pct"] is None
    assert stats["reachability_pct"] is None
