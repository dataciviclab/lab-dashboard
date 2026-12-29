"""
Fonti dati condivise per il dashboard.

Architettura:
  ACB (2 JSON) — catalogo, radar, segnali, discussions, PR, issues, analyses.
  SO direct (5 file) — radar history, source dashboard, source reports,
                        catalog signals, inventory report.
  GCS DuckDB — verify parquet.

I path GCS seguono il path contract canonico esposto da ``lab_connectors.gcs``
(``paths.json``).
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

import streamlit as st
import yaml
from lab_connectors.duckdb import safe_connect
from lab_connectors.gcs import CLEAN_BUCKET, https_url, public_url
from lab_connectors.http import HttpClient, ResponseLike
from lab_connectors.registry import to_url_slug

# Identità nei usage log GCS: senza, le letture della dashboard risultano
# `duckdb/vX python/3.12`, indistinguibili da build, MCP o script.
# Va impostata prima di qualunque connessione (le connessioni sono lazy).
os.environ.setdefault("DCL_CLIENT_NAME", "dcl-lab-dashboard/0.1.0")

LOGO_URL = "https://raw.githubusercontent.com/dataciviclab/lab-dashboard/main/static/logo.jpg"

# ── URLs ──────────────────────────────────────────────────────────────────────
ACB_BASE = "https://raw.githubusercontent.com/dataciviclab/agent-context-builder/context"
TOPIC_INDEX_URL = f"{ACB_BASE}/topic_index.json"
WORKSPACE_TRIAGE_URL = f"{ACB_BASE}/workspace_triage.json"
SO_BASE = "https://raw.githubusercontent.com/dataciviclab/source-observatory/main"
INVENTORY_REPORT_URL = public_url(
    f"gs://{CLEAN_BUCKET}/catalog_inventory/catalog_inventory_report.json"
)

# ── HTTP client ───────────────────────────────────────────────────────────────
_LAST_FETCH: dict[str, datetime] = {}

_HTTP = HttpClient(timeout=15, max_retries=3, retry_backoff=0.5, use_session=True)


def _get(url: str) -> ResponseLike:
    """GET via lab-connectors; alza un errore leggibile su rete o HTTP >= 400."""
    result = _HTTP.get(url)
    if not result.is_ok or result.response is None:
        raise RuntimeError(str(result.err or "HTTP request failed"))
    if result.response.status_code >= 400:
        raise RuntimeError(f"HTTP {result.response.status_code}")
    return result.response


def _fetch_json(url: str) -> Any:
    r = _get(url)
    _LAST_FETCH[url] = datetime.now(timezone.utc)
    return r.json()


def _fetch_yaml(url: str) -> dict:
    r = _get(url)
    _LAST_FETCH[url] = datetime.now(timezone.utc)
    return yaml.safe_load(r.text) or {}


# ══════════════════════════════════════════════════════════════════════════════
# ACB loaders
# ══════════════════════════════════════════════════════════════════════════════


@st.cache_data(ttl=300, show_spinner=False)
def load_topic_index() -> dict[str, Any]:
    try:
        return _fetch_json(TOPIC_INDEX_URL)
    except Exception as e:
        st.error(f"❌ Topic index non disponibile: {e}")
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def load_usage() -> dict[str, dict[str, Any]]:
    """Uso per fonte — da `topic_index.usage` (ACB), con fallback sui datasets.

    ACB calcola il conteggio dai propri dataset; il dashboard non legge più
    `datasets_in_use` da SO. Il fallback copre il rollout, quando il branch
    `context` pubblica ancora un topic_index senza `usage`.
    """
    ti = load_topic_index()
    usage = ti.get("usage")
    if isinstance(usage, dict) and usage:
        return usage

    sources = ti.get("sources") or {}
    datasets = ti.get("datasets") or {}
    computed: dict[str, dict[str, Any]] = {}
    for source_id in sorted(set(datasets) | set(sources)):
        entries = datasets.get(source_id) or []
        computed[str(source_id)] = {
            "n_datasets": len(entries),
            "n_published": sum(1 for ds in entries if ds.get("published")),
            "tracked": source_id in sources,
        }
    return computed


@st.cache_data(ttl=300, show_spinner=False)
def load_datasets_by_source() -> dict[str, list[dict[str, Any]]]:
    """Dataset per source_id — da `topic_index.datasets` (ACB)."""
    return load_topic_index().get("datasets") or {}


@st.cache_data(ttl=300, show_spinner=False)
def load_workspace_triage() -> dict[str, Any]:
    try:
        return _fetch_json(WORKSPACE_TRIAGE_URL)
    except Exception as e:
        st.error(f"❌ Workspace triage non disponibile: {e}")
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def load_catalog() -> dict[str, Any]:
    """Catalogo dataset — tutti i dataset da tutti i repo, con details."""
    ti = load_topic_index()
    all_datasets = []
    for source, ds_list in ti.get("datasets", {}).items():
        for ds in ds_list:
            entry = dict(ds)
            entry["source"] = source
            all_datasets.append(entry)
    return {"datasets": all_datasets}


@st.cache_data(ttl=300, show_spinner=False)
def load_signals() -> dict[str, Any]:
    """Stato pipeline per dataset — da topic_index (registry v2).

    Una voce per dataset: `status` = check aperto (warn/error) se esiste,
    altrimenti `ok`; `run` = `last_run` (ultima esecuzione reale). La lista è
    derivata qui, non nel registry: il file non porta più una riga "ok" per
    ogni dataset (era il 16% senza informazione).
    """
    topic_index = load_topic_index()
    checks_by_id: dict[str, list[dict[str, Any]]] = {}
    for check in topic_index.get("checks") or []:
        if not isinstance(check, dict):
            continue
        checks_by_id.setdefault(str(check.get("id") or ""), []).append(check)

    signals = []
    for entries in (topic_index.get("datasets") or {}).values():
        for ds in entries or []:
            slug = ds.get("slug")
            if not slug:
                continue
            dataset_checks = checks_by_id.get(slug, [])
            statuses = {str(c.get("status") or "") for c in dataset_checks}
            if "error" in statuses:
                status = "error"
            elif "warn" in statuses:
                status = "warn"
            else:
                status = "ok"
            details = [str(c.get("detail") or "") for c in dataset_checks if c.get("detail")]
            actions = [str(c.get("action") or "") for c in dataset_checks if c.get("action")]
            run = ds.get("last_run") or {}
            signals.append(
                {
                    "id": slug,
                    "label": slug,
                    "status": status,
                    "detail": "; ".join(dict.fromkeys(details)),
                    "action": "; ".join(dict.fromkeys(actions)),
                    "check_count": len(dataset_checks),
                    "checks": [
                        {
                            "rule": c.get("rule", ""),
                            "status": c.get("status", ""),
                            "detail": c.get("detail", ""),
                            "action": c.get("action", ""),
                        }
                        for c in dataset_checks
                    ],
                    "run": {
                        "year": run.get("year"),
                        "started_at": run.get("at"),
                        "status": run.get("status"),
                    }
                    if run
                    else {},
                }
            )
    triage = load_workspace_triage()
    return {
        "schema_version": "3",
        "signals": signals,
        "pipeline_state": triage.get("pipeline_state", {}),
    }


@st.cache_data(ttl=300, show_spinner=False)
def load_radar() -> dict[str, Any]:
    """Radar fonti — 36 fonti da workspace_triage.radar."""
    triage = load_workspace_triage()
    radar = triage.get("radar", {})
    return {
        "generated_at": radar.get("generated_at", ""),
        "probe_date": radar.get("probe_date", ""),
        "sources_total": radar.get("sources_total", 0),
        "status_counts": {
            "GREEN": radar.get("green", 0),
            "YELLOW": radar.get("yellow", 0),
            "RED": radar.get("red", 0),
        },
        "persistent_red": radar.get("persistent_red", 0),
        "sources": radar.get("sources", []),
    }


@st.cache_data(ttl=300, show_spinner=False)
def load_explorer_datasets() -> set[str]:
    """Dataset slug Explorer — da topic_index.explorer_themes."""
    ti = load_topic_index()
    slugs: set[str] = set()
    for t in ti.get("explorer_themes", []):
        slugs.update(t.get("datasets", []))
    return slugs


@st.cache_data(ttl=300, show_spinner=False)
def load_analyses() -> list[dict[str, Any]]:
    """Analisi pubblicate — da topic_index.analyses."""
    ti = load_topic_index()
    return ti.get("analyses", [])


@st.cache_data(ttl=300, show_spinner=False)
def load_operational_topics() -> dict[str, Any]:
    """Temi operativi (pipeline/governance/infrastructure) — da topic_index."""
    ti = load_topic_index()
    return ti.get("operational_topics", {})


@st.cache_data(ttl=300, show_spinner=False)
def load_source_health() -> dict[str, Any]:
    """Salute fonti: regressions + drift alerts — da workspace_triage.source_health."""
    triage = load_workspace_triage()
    return triage.get("source_health", {})


@st.cache_data(ttl=300, show_spinner=False)
def load_discussions() -> list[dict[str, Any]]:
    """Discussioni recenti — da workspace_triage.discussions."""
    triage = load_workspace_triage()
    return triage.get("discussions", [])[:15]


# ══════════════════════════════════════════════════════════════════════════════
# SO direct loaders
# ══════════════════════════════════════════════════════════════════════════════


@st.cache_data(ttl=300, show_spinner=False)
def load_radar_history() -> dict[str, Any]:
    try:
        return _fetch_json(f"{SO_BASE}/data/radar/radar_history.json")
    except Exception as e:
        st.error(f"❌ Radar history non disponibile: {e}")
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def load_sources_registry() -> dict[str, Any]:
    """Registro fonti — da SO sources_registry.yaml (per-source: protocol, observation_mode)."""
    try:
        return _fetch_yaml(f"{SO_BASE}/data/radar/sources_registry.yaml")
    except Exception as e:
        st.error(f"❌ Sources registry non disponibile: {e}")
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def load_sources_dashboard() -> dict[str, Any]:
    try:
        return _fetch_json(f"{SO_BASE}/data/reports/sources_dashboard.json")
    except Exception as e:
        st.error(f"❌ Sources dashboard non disponibile: {e}")
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def load_source_report(source_id: str) -> dict[str, Any]:
    try:
        return _fetch_json(f"{SO_BASE}/data/reports/source_reports/{source_id}.json")
    except Exception as e:
        st.error(f"❌ Source report non disponibile per '{source_id}': {e}")
        return {}


@st.cache_data(ttl=300, show_spinner=False)
def load_catalog_signals() -> dict[str, Any]:
    """Segnali catalogo — da SO catalog_signals.json (per-source: result, metric_value)."""
    try:
        return _fetch_json(f"{SO_BASE}/data/catalog/catalog_signals.json")
    except Exception as e:
        st.error(f"❌ Catalog signals non disponibile: {e}")
        return {}


@st.cache_data(ttl=600, show_spinner=False)
def load_inventory_report() -> dict[str, Any]:
    try:
        return _fetch_json(INVENTORY_REPORT_URL)
    except Exception as e:
        st.error(f"❌ Inventory report non disponibile: {e}")
        return {}


# ══════════════════════════════════════════════════════════════════════════════
# GCS helpers
# ══════════════════════════════════════════════════════════════════════════════


def verify_parquet(slug: str, year: int) -> dict[str, Any]:
    path = https_url("clean", "clean_parquet", slug=slug, year=year)
    # `duckdb.connect()` grezza ignora `DCL_CLIENT_NAME` (custom_user_agent si
    # imposta solo alla connessione): le letture della dashboard risultavano
    # anonime nei usage log GCS.
    with safe_connect() as con:
        df = con.sql("SELECT COUNT(*) AS records FROM read_parquet(?)", params=[path]).df()
    return {"slug": slug, "year": year, "records": int(df["records"].iloc[0])}


# ── Utilities ─────────────────────────────────────────────────────────────────


def de_slug(di_slug: str) -> str:
    """Slug interno → slug URL Explorer.

    Alias sottile di ``lab_connectors.registry.to_url_slug`` (fonte unica
    degli override editoriali): mantenuto perché le pagine lo importano.
    """
    return to_url_slug(di_slug)


def data_freshness_note() -> None:
    if _LAST_FETCH:
        t = max(_LAST_FETCH.values())
        st.caption(f"📡 Dati caricati: {t.strftime('%d/%m/%Y %H:%M')} UTC")


def signals_by_source(signals: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Mappa i segnali SO per `source_id`.

    Il contratto legacy usa ``source``; ``source_id`` resta accettato per
    artifact vecchi. La chiave vuota viene scartata.
    """
    mapped: dict[str, dict[str, Any]] = {}
    for signal in signals:
        # source_id: compatibilità con artifact precedenti a source-observatory#456.
        # Da rimuovere quando il payload pubblicato usa solo `source`.
        key = signal.get("source") or signal.get("source_id")
        if key:
            mapped[str(key)] = signal
    return mapped


def coverage_stats(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggrega copertura probed e readiness dalle righe dashboard SO.

    Con artifact H5 usa `groups_probed/groups_total`; con artifact vecchi
    restituisce `groups_total=0` così la pagina usa il fallback legacy.
    """
    groups_total = sum(int(s.get("groups_total") or 0) for s in sources)
    groups_probed = sum(int(s.get("groups_probed") or 0) for s in sources)
    groups_reachable = sum(int(s.get("reachable") or 0) for s in sources)
    readiness_applicable = sum(1 for s in sources if s.get("readiness_applicable") is True)
    readiness_missing = sum(1 for s in sources if s.get("readiness_applicable") is False)
    return {
        "groups_total": groups_total,
        "groups_probed": groups_probed,
        "groups_reachable": groups_reachable,
        "coverage_probed_pct": (
            round(groups_probed / groups_total * 100, 1) if groups_total else None
        ),
        "reachability_pct": (
            round(groups_reachable / groups_probed * 100, 1) if groups_probed else None
        ),
        "readiness_applicable": readiness_applicable,
        "readiness_missing": readiness_missing,
    }
