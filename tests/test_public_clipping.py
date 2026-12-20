from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.operational_workbook import OperationalWorkbookError, append_review_rows
from src.excel_homologation import build_workbook_bytes


def collector() -> dict:
    return {
        "format": 1,
        "provider": "GDELT DOC 2.0",
        "credentials_persisted": False,
        "raw_response_persisted": False,
        "production_enabled": False,
        "window": {"start": "2026-12-14T00:00:00Z", "end": "2026-12-20T23:59:59Z"},
        "items": [
            {
                "title": "Nota fiscal: condomínio terá de emitir?",
                "url": "https://example.invalid/direcional?utm_source=x",
                "source": "DIRECIONAL CONDOMÍNIOS",
                "published_at": "2026-12-18T10:00:00",
                "text": "A professora Rosely Schwartz, da FECAP, comenta o tema.",
            },
            {
                # Duplicata da mesma URL canônica dentro da coleta.
                "title": "Nota fiscal: condomínio terá de emitir?",
                "url": "https://example.invalid/direcional",
                "source": "DIRECIONAL CONDOMÍNIOS",
                "published_at": "2026-12-18T10:00:00",
                "text": "A professora Rosely Schwartz, da FECAP, comenta o tema.",
            },
            {
                "title": "FECAP abre inscrições",
                "url": "https://example.invalid/inscricoes",
                "source": "Portal Exemplo",
                "published_at": "2026-12-19T09:00:00",
                "text": "A FECAP abriu inscrições para o próximo semestre.",
            },
            {
                "title": "Mercado em alta",
                "url": "https://example.invalid/mercado",
                "source": "Portal Exemplo",
                "published_at": "2026-12-19T11:00:00",
                "text": "Bolsa fecha em alta sem relação com a instituição.",
            },
        ],
    }


def run_script(copy_path: Path, collector_path: Path, evidence: Path) -> dict:
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "run_public_clipping.py"),
            "--once",
            "--workbook-copy", str(copy_path),
            "--collector-json", str(collector_path),
            "--evidence", str(evidence),
            "--correlation-id", "test-public-clipping-1",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(evidence.read_text(encoding="utf-8"))


def sheet_text(payload: bytes, sheet: str) -> str:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = {
            "Dezembro": "xl/worksheets/sheet12.xml",
            "Revisao": "xl/worksheets/sheet13.xml",
        }
        return archive.read(names[sheet]).decode("utf-8")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        collector_path = tmp_path / "collector.json"
        collector_path.write_text(json.dumps(collector()), encoding="utf-8")
        copy_path = tmp_path / "Clipping_2026-copia-local.xlsx"
        evidence = tmp_path / "evidence.json"

        first = run_script(copy_path, collector_path, evidence)
        assert first["status"] == "PASS"
        assert first["collected_items"] == 4
        assert first["unique_items"] == 3
        assert first["counts"] == {"items": 3, "include": 1, "review": 1, "exclude": 1}
        assert first["appended_month_rows"] == 1
        assert first["appended_review_rows"] == 1
        assert first["replay_appended"] == 0
        assert first["replay_byte_identical"] is True
        assert first["operational_workbook_touched"] is False
        assert first["copy_seeded"] is True

        payload = copy_path.read_bytes()
        assert "example.invalid/direcional" in sheet_text(payload, "Dezembro")
        assert "example.invalid/inscricoes" in sheet_text(payload, "Revisao")
        assert "example.invalid/mercado" not in sheet_text(payload, "Dezembro")
        assert "example.invalid/mercado" not in sheet_text(payload, "Revisao")

        # Segunda execução completa: nada novo, arquivo byte-idêntico.
        second = run_script(copy_path, collector_path, evidence)
        assert second["appended_month_rows"] == 0
        assert second["appended_review_rows"] == 0
        assert second["duplicate_month_rows"] == 1
        assert second["duplicate_review_rows"] == 1
        assert second["copy_sha256_before"] == second["copy_sha256_after"]
        assert copy_path.read_bytes() == payload

        # Nome operacional exato é recusado sem criar arquivo.
        operational = tmp_path / "Clipping_2026.xlsx"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "run_public_clipping.py"),
                "--once",
                "--workbook-copy", str(operational),
                "--collector-json", str(collector_path),
                "--evidence", str(evidence),
            ],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 50
        assert not operational.exists()

    # append_review_rows fail-closed sem aba Revisao.
    people = {"Rosely Schwartz": "Extensão"}
    workbook, _ = build_workbook_bytes(collector(), people, {})
    row = ["19/12/2026", "Portal", "Título", "motivo", "https://example.invalid/x", "k1"]
    appended = append_review_rows(workbook, [row])
    assert appended.evidence["appended_count"] == 1
    replay = append_review_rows(appended.workbook, [row])
    assert replay.evidence["no_op"] is True
    assert replay.workbook == appended.workbook
    try:
        append_review_rows(b"not-xlsx", [row])
    except OperationalWorkbookError:
        pass
    else:
        raise AssertionError("append_review_rows deveria falhar fechado")

    # --check não coleta nem escreve.
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_public_clipping.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    assert "operational_workbook_refused=true" in proc.stdout
    print("test_public_clipping: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
