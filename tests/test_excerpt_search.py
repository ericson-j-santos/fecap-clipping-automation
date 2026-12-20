from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from excerpt_search import (
    ExcerptSearchError,
    build_query,
    extract_excerpts,
    read_document_text,
    search_excerpts,
)
from gdelt_api import GdeltError

SCRIPT = ROOT / "scripts" / "search_excerpt_channels.py"

TEXT = (
    "A professora Rosely Schwartz, da FECAP, afirmou que o condomínio "
    "precisará emitir nota fiscal eletrônica a partir de janeiro de 2027. "
    "Segundo a especialista, a mudança afeta administradoras de todo o "
    "país e exige adaptação dos sistemas de cobrança mensal. "
    "Clique aqui para saber mais sobre o assunto agora mesmo hoje. "
    "O levantamento ouviu 214 síndicos em capitais brasileiras durante "
    "o mês de novembro e apontou preocupação com o custo operacional. "
    "Para Schwartz, o prazo de transição é curto e as empresas menores "
    "terão mais dificuldade para cumprir a nova obrigação fiscal."
)


def make_docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(
        f"<w:p><w:r><w:t>{paragraph}</w:t></w:r></w:p>"
        for paragraph in paragraphs
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)


def window() -> tuple[datetime, datetime]:
    return (
        datetime(2026, 7, 1, tzinfo=timezone.utc),
        datetime(2026, 12, 20, 23, 59, 59, tzinfo=timezone.utc),
    )


def test_read_docx_and_txt() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        docx = Path(tmp) / "noticia.docx"
        make_docx(docx, ["Primeiro parágrafo da notícia.", "Segundo parágrafo."])
        assert read_document_text(docx) == (
            "Primeiro parágrafo da notícia.\nSegundo parágrafo."
        )
        txt = Path(tmp) / "noticia.txt"
        txt.write_text("Texto simples da notícia.", encoding="utf-8")
        assert read_document_text(txt) == "Texto simples da notícia."
        pdf = Path(tmp) / "noticia.pdf"
        pdf.write_bytes(b"%PDF")
        try:
            read_document_text(pdf)
        except ExcerptSearchError:
            pass
        else:
            raise AssertionError("formato não suportado deveria ser recusado")


def test_extract_excerpts_is_deterministic_and_skips_boilerplate() -> None:
    first = extract_excerpts(TEXT, max_excerpts=3)
    second = extract_excerpts(TEXT, max_excerpts=3)
    assert first == second
    assert 1 <= len(first) <= 3
    assert all("Clique aqui" not in excerpt for excerpt in first)
    assert any("Rosely Schwartz" in excerpt for excerpt in first)
    assert build_query(first[0]).startswith('"')
    assert build_query(first[0]).endswith('"')


def test_extract_excerpts_without_representative_text_fails_closed() -> None:
    try:
        extract_excerpts("Texto curto. Sem conteúdo.")
    except ExcerptSearchError:
        pass
    else:
        raise AssertionError("documento sem trecho deveria falhar fechado")


def test_search_groups_channels_and_confirms_only_with_page_reread() -> None:
    excerpts = extract_excerpts(TEXT, max_excerpts=2)
    queries = [build_query(excerpt) for excerpt in excerpts]
    articles = {
        queries[0]: [
            {
                "title": "Condomínio terá de emitir nota fiscal",
                "url": "https://portal-exemplo.com.br/materia?utm_source=x",
                "domain": "portal-exemplo.com.br",
                "seendate": "20261218T100000Z",
            },
            {
                # Duplicata da mesma URL canônica.
                "title": "Condomínio terá de emitir nota fiscal",
                "url": "https://portal-exemplo.com.br/materia",
                "domain": "portal-exemplo.com.br",
                "seendate": "20261218T100000Z",
            },
            {
                "title": "Nota fiscal para condomínios",
                "url": "https://jornal-exemplo.com/nota",
                "domain": "jornal-exemplo.com",
                "seendate": "20261219T090000Z",
            },
        ],
        queries[1]: [],
    }

    def fetcher(start, end, *, query, max_records):
        return articles.get(query, [])

    def page_fetcher(url: str) -> str:
        if "portal-exemplo" in url:
            return TEXT
        raise GdeltError("página indisponível")

    start, end = window()
    result = search_excerpts(
        excerpts, start, end, fetcher=fetcher, page_fetcher=page_fetcher
    )
    assert result["counts"]["excerpts_searched"] == 2
    assert result["counts"]["excerpts_found"] == 1
    assert result["counts"]["excerpts_not_found"] == 1
    assert result["counts"]["channels_found"] == 2
    assert result["counts"]["channels_confirmed"] == 1
    confirmed, candidate = result["channels"]
    assert confirmed["channel"] == "portal-exemplo.com.br"
    assert confirmed["status"] == "confirmed"
    assert len(confirmed["articles"]) == 1
    assert confirmed["articles"][0]["url"] == (
        "https://portal-exemplo.com.br/materia"
    )
    assert candidate["channel"] == "jornal-exemplo.com"
    assert candidate["status"] == "candidate"
    assert candidate["articles"][0]["verification"] == "candidate_unverified"


def test_search_without_results_invents_no_channel() -> None:
    start, end = window()
    result = search_excerpts(
        extract_excerpts(TEXT, max_excerpts=1),
        start,
        end,
        fetcher=lambda *args, **kwargs: [],
        page_fetcher=lambda url: "",
    )
    assert result["channels"] == []
    assert result["counts"]["channels_found"] == 0
    assert result["excerpts"][0]["status"] == "not_found"


def test_search_all_errors_fails_closed() -> None:
    def fetcher(start, end, *, query, max_records):
        raise GdeltError("indisponível")

    start, end = window()
    try:
        search_excerpts(
            extract_excerpts(TEXT, max_excerpts=1),
            start,
            end,
            fetcher=fetcher,
            page_fetcher=lambda url: "",
        )
    except ExcerptSearchError:
        pass
    else:
        raise AssertionError("falha em todos os trechos deveria falhar fechado")


def test_cli_offline_writes_evidence() -> None:
    excerpts = extract_excerpts(TEXT, max_excerpts=2)
    query = build_query(excerpts[0])
    payload = {
        "by_query": {
            query: [
                {
                    "title": "Condomínio terá de emitir nota fiscal",
                    "url": "https://portal-exemplo.com.br/materia",
                    "domain": "portal-exemplo.com.br",
                    "seendate": "20261218T100000Z",
                }
            ]
        },
        "pages": {"https://portal-exemplo.com.br/materia": TEXT},
    }
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        document = tmp_path / "noticia.docx"
        make_docx(document, [TEXT])
        search_json = tmp_path / "search.json"
        search_json.write_text(json.dumps(payload), encoding="utf-8")
        evidence = tmp_path / "evidence.json"
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--input",
                str(document),
                "--search-json",
                str(search_json),
                "--evidence",
                str(evidence),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        data = json.loads(evidence.read_text(encoding="utf-8"))
        assert data["status"] == "PASS"
        assert data["counts"]["channels_confirmed"] == 1
        assert data["channels"][0]["channel"] == "portal-exemplo.com.br"
        assert "portal-exemplo.com.br [confirmed]" in completed.stdout


def test_cli_check() -> None:
    completed = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0
    assert "credentials_required=false" in completed.stdout
    assert "workbook_touched=false" in completed.stdout
