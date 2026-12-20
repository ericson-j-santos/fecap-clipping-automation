from __future__ import annotations

"""Clipping FECAP por coleta pública agendada, sobre cópia local do Excel.

Fluxo aprovado em 20/12/2026, sem chave Knewin e sem administrador
Microsoft 365: GDELT DOC 2.0 (fallback já existente) -> classificação
include/review/exclude -> deduplicação por URL canônica -> append
idempotente nas abas mensais e na fila Revisao de uma CÓPIA local ->
releitura do arquivo gravado -> replay sem duplicação e byte-idêntico.

Nunca escreve no arquivo operacional: o destino precisa ser uma cópia
local e o nome operacional exato é recusado. Sem agendamento embutido:
quem agenda é o workflow proposto em docs/public-clipping-schedule.yml.template,
que só entra em .github/workflows/ após merge autorizado.
"""

import argparse
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from src.excel_homologation import (
    build_model,
    build_workbook_bytes,
    classify_items,
    validate_collector_output,
)
from src.gdelt_api import GdeltError, collect_fecap_public
from src.operational_workbook import (
    OperationalWorkbookError,
    append_month_rows,
    append_review_rows,
)

CONTRACT = "fecap-public-clipping/1.0.0"
OPERATIONAL_BASENAME = "clipping_2026.xlsx"
DEFAULT_PEOPLE = ROOT / "config" / "people.json"
DEFAULT_ENRICHMENT = ROOT / "config" / "video_enrichment.json"
DEFAULT_EVIDENCE = ROOT / "evidence" / "private" / "public-clipping-run.json"


def _load_object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON deve ser objeto: {path}")
    return value


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _digest(payload: bytes) -> str:
    return sha256(payload).hexdigest()


def _guard_local_copy(path: Path) -> None:
    if path.name.casefold() == OPERATIONAL_BASENAME:
        raise ValueError(
            "destino recusado: nome do arquivo operacional; use uma cópia local "
            "(ex.: Clipping_2026-copia-local.xlsx)"
        )
    if path.suffix.casefold() != ".xlsx":
        raise ValueError("cópia local deve ser .xlsx")


def _seed_copy(people: dict, enrichment: dict) -> bytes:
    empty = {
        "format": 1,
        "credentials_persisted": False,
        "raw_response_persisted": False,
        "production_enabled": False,
        "items": [],
    }
    workbook, _ = build_workbook_bytes(empty, people, {}, enrichment_rules=enrichment)
    return workbook


def _apply(workbook: bytes, model: dict) -> tuple[bytes, dict, dict]:
    months = append_month_rows(workbook, model["month_rows"])
    review = append_review_rows(months.workbook, model["review_rows"])
    return review.workbook, months.evidence, review.evidence


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    os.close(fd)
    temp = Path(temp_name)
    try:
        temp.write_bytes(payload)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Coleta pública FECAP agendável sobre cópia local do Excel"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--workbook-copy",
        type=Path,
        help="cópia local .xlsx (criada vazia no contrato se não existir)",
    )
    parser.add_argument("--days", type=int, default=7, help="janela móvel em dias")
    parser.add_argument("--max-records", type=int, default=250)
    parser.add_argument("--correlation-id")
    parser.add_argument(
        "--collector-json",
        type=Path,
        help="payload já coletado (teste/offline); sem ele, coleta GDELT ao vivo",
    )
    parser.add_argument("--people", type=Path, default=DEFAULT_PEOPLE)
    parser.add_argument("--enrichment", type=Path, default=DEFAULT_ENRICHMENT)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    return parser.parse_args(argv)


def main() -> int:
    ns = parse_args(sys.argv[1:])
    if ns.check:
        print(
            f"contract={CONTRACT} provider=gdelt-doc-2.0 credentials_required=false "
            "local_copy_only=true operational_workbook_refused=true "
            "review_queue=true reread=true replay_byte_identical=true "
            "scheduled=false production_enabled=false"
        )
        return 0
    if not ns.once:
        print("BLOCKED: --once obrigatório", file=sys.stderr)
        return 50
    if ns.workbook_copy is None:
        print("BLOCKED: --workbook-copy é obrigatório", file=sys.stderr)
        return 50
    if not 1 <= ns.days <= 92:
        print("BLOCKED: --days deve estar entre 1 e 92", file=sys.stderr)
        return 50
    correlation_id = (ns.correlation_id or f"public-clipping-{uuid4()}").strip()
    if re.fullmatch(r"[A-Za-z0-9._:-]{8,160}", correlation_id) is None:
        print("BLOCKED: correlation_id inválido", file=sys.stderr)
        return 50

    try:
        _guard_local_copy(ns.workbook_copy)
        people = _load_object(ns.people)
        enrichment = _load_object(ns.enrichment)
        if ns.collector_json is not None:
            payload = _load_object(ns.collector_json)
            window = payload.get("window")
        else:
            end_day = datetime.now(timezone.utc).date()
            start_day = end_day - timedelta(days=ns.days - 1)
            start = datetime.combine(start_day, time.min, tzinfo=timezone.utc)
            end = datetime.combine(end_day, time(23, 59, 59), tzinfo=timezone.utc)
            known_people = tuple(
                str(name).strip() for name in people if str(name).strip()
            )
            payload = collect_fecap_public(
                start, end, max_records=ns.max_records, known_people=known_people
            )
            window = payload.get("window")
        candidates = validate_collector_output(payload)
        # Deduplicação dentro da própria coleta, por URL canônica.
        seen: set[str] = set()
        unique = []
        for candidate in candidates:
            from src.clipping import canonical_url

            key = canonical_url(candidate.url)
            if key in seen:
                continue
            seen.add(key)
            unique.append(candidate)
        classified = classify_items(unique, people, {}, enrichment)
        model = build_model(classified)

        seeded = not ns.workbook_copy.is_file()
        original = (
            _seed_copy(people, enrichment)
            if seeded
            else ns.workbook_copy.read_bytes()
        )
        updated, month_evidence, review_evidence = _apply(original, model)
        if seeded or updated != original:
            _atomic_write(ns.workbook_copy, updated)
        # Releitura independente do destino e replay sobre o que foi gravado.
        reread = ns.workbook_copy.read_bytes()
        replay, replay_months, replay_review = _apply(reread, model)
        replay_ok = (
            replay == reread
            and replay_months["appended_count"] == 0
            and replay_review["appended_count"] == 0
        )
        if not replay_ok:
            raise ValueError("replay duplicou ou alterou a cópia local")
    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
        GdeltError,
        OperationalWorkbookError,
    ) as exc:
        payload_evidence = {
            "status": "BLOCKED",
            "contract": CONTRACT,
            "correlation_id": correlation_id,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "scheduled": False,
            "production_enabled": False,
            "credentials_persisted": False,
            "secrets_captured": False,
        }
        _write_json(ns.evidence, payload_evidence)
        print(f"BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 50

    evidence = {
        "status": "PASS",
        "contract": CONTRACT,
        "correlation_id": correlation_id,
        "provider": payload.get("provider", "collector-json"),
        "window": window,
        "counts": model["counts"],
        "collected_items": len(candidates),
        "unique_items": len(unique),
        "appended_month_rows": month_evidence["appended_count"],
        "duplicate_month_rows": month_evidence["duplicate_count"],
        "appended_review_rows": review_evidence["appended_count"],
        "duplicate_review_rows": review_evidence["duplicate_count"],
        "copy_seeded": seeded,
        "copy_path": str(ns.workbook_copy),
        "copy_sha256_before": _digest(original),
        "copy_sha256_after": _digest(reread),
        "reread_sha256": _digest(reread),
        "replay_appended": replay_months["appended_count"]
        + replay_review["appended_count"],
        "replay_byte_identical": replay == reread,
        "operational_workbook_touched": False,
        "scheduled": False,
        "production_enabled": False,
        "credentials_persisted": False,
        "raw_response_persisted": False,
        "secrets_captured": False,
    }
    _write_json(ns.evidence, evidence)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
