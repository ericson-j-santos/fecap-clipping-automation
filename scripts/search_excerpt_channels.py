from __future__ import annotations

"""Descobre canais de publicação pesquisando trechos do Word da notícia.

Automatiza a etapa manual da rotina: pegar trechos do texto em Word e
pesquisar cada trecho para descobrir em quais canais de comunicação a
notícia pode ter sido publicada. Usa a fonte pública já existente
(GDELT DOC 2.0), sem chave e sem escrever em planilha alguma: a saída é
um JSON de evidência com os canais encontrados, link e estado de
conferência (confirmed só com o trecho relido na página; candidate vai
para revisão humana). Trecho sem retorno não prova ausência de
publicação, porque a cobertura pública é menor que a do serviço
contratado.
"""

import argparse
from datetime import datetime, time, timedelta, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from src.excerpt_search import (
    CONTRACT,
    ExcerptSearchError,
    document_fingerprint,
    extract_excerpts,
    read_document_text,
    search_excerpts,
)
from src.gdelt_api import GdeltError

DEFAULT_EVIDENCE = (
    ROOT / "evidence" / "private" / "excerpt-channel-search.json"
)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Pesquisa trechos do Word da notícia e lista os canais "
            "de comunicação encontrados, com link e evidência"
        )
    )
    parser.add_argument("--check", action="store_true")
    parser.add_argument(
        "--input",
        type=Path,
        help="documento Word (.docx) ou texto (.txt/.md) da notícia",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=180,
        help="janela de pesquisa em dias (padrão: 180)",
    )
    parser.add_argument("--max-excerpts", type=int, default=5)
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="não relê as páginas; tudo fica candidate para revisão",
    )
    parser.add_argument(
        "--search-json",
        type=Path,
        help="respostas já coletadas por trecho (teste/offline)",
    )
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    return parser.parse_args(argv)


def _offline_fetcher(payload: dict):
    by_query = payload.get("by_query")
    if not isinstance(by_query, dict):
        raise ValueError("search-json deve conter objeto by_query")

    def fetcher(start, end, *, query, max_records):
        articles = by_query.get(query, [])
        if not isinstance(articles, list):
            raise ValueError("by_query deve mapear consulta para lista")
        return articles

    return fetcher


def main() -> int:
    ns = parse_args(sys.argv[1:])
    if ns.check:
        print(
            f"contract={CONTRACT} provider=gdelt-doc-2.0 "
            "credentials_required=false input=docx/txt/md "
            "confirmed_requires_page_reread=true "
            "candidate_goes_to_review=true workbook_touched=false "
            "production_enabled=false"
        )
        return 0
    if ns.input is None:
        print("BLOCKED: --input é obrigatório", file=sys.stderr)
        return 50
    if not 1 <= ns.days <= 3650:
        print("BLOCKED: --days deve estar entre 1 e 3650", file=sys.stderr)
        return 50
    if not 1 <= ns.max_excerpts <= 20:
        print("BLOCKED: --max-excerpts deve estar entre 1 e 20", file=sys.stderr)
        return 50

    try:
        text = read_document_text(ns.input)
        excerpts = extract_excerpts(text, max_excerpts=ns.max_excerpts)
        end_day = datetime.now(timezone.utc).date()
        start_day = end_day - timedelta(days=ns.days - 1)
        start = datetime.combine(start_day, time.min, tzinfo=timezone.utc)
        end = datetime.combine(end_day, time(23, 59, 59), tzinfo=timezone.utc)
        kwargs: dict = {"verify_pages": not ns.no_verify}
        if ns.search_json is not None:
            payload = json.loads(ns.search_json.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("search-json deve ser objeto")
            kwargs["fetcher"] = _offline_fetcher(payload)
            pages = payload.get("pages")
            if isinstance(pages, dict):
                def page_fetcher(url, _pages=pages):
                    if url not in _pages:
                        raise GdeltError("página não coletada no payload offline")
                    return str(_pages[url])

                kwargs["page_fetcher"] = page_fetcher
        result = search_excerpts(excerpts, start, end, **kwargs)
    except (
        OSError,
        json.JSONDecodeError,
        ValueError,
        GdeltError,
        ExcerptSearchError,
    ) as exc:
        print(f"BLOCKED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 50

    evidence = {
        "status": "PASS",
        "input": str(ns.input),
        "document_sha256": document_fingerprint(text),
        **result,
    }
    ns.evidence.parent.mkdir(parents=True, exist_ok=True)
    ns.evidence.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    counts = evidence["counts"]
    print(
        f"Trechos pesquisados: {counts['excerpts_searched']} | "
        f"com retorno: {counts['excerpts_found']} | "
        f"sem retorno: {counts['excerpts_not_found']} | "
        f"canais: {counts['channels_found']} "
        f"({counts['channels_confirmed']} confirmados)"
    )
    for channel in evidence["channels"]:
        print(f"- {channel['channel']} [{channel['status']}]")
        for article in channel["articles"]:
            print(f"  {article['title']} — {article['url']}")
    if not evidence["channels"]:
        print(
            "Nenhum canal encontrado na fonte pública. Isso não prova "
            "que a notícia não foi publicada."
        )
    print(f"Evidência: {ns.evidence}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
