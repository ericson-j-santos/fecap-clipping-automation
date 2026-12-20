from __future__ import annotations

"""Pesquisa de trechos do texto em Word para descobrir canais de publicação.

Etapa manual da rotina de clipping automatizada: em vez de uma pessoa
copiar trechos do documento Word da notícia e pesquisar cada trecho para
descobrir em quais canais de comunicação ela pode ter sido publicada,
esta etapa:

1. lê o texto (.docx, .txt ou .md) sem dependência externa;
2. extrai trechos representativos e distintivos do próprio texto;
3. pesquisa cada trecho como frase exata na fonte pública já existente
   (GDELT DOC 2.0, via ``gdelt_api.fetch_articles``);
4. agrupa os resultados por canal (domínio), com link e evidência;
5. quando possível, relê a página encontrada e só marca ``confirmed``
   se as palavras do trecho realmente estiverem nela.

Nada é inventado: canal só aparece se a fonte pública retornou a
matéria, e ``confirmed`` só aparece com o trecho conferido na página.
Resultado sem conferência fica ``candidate`` para revisão humana, e
trecho sem retorno fica ``not_found`` — ausência na fonte pública não
prova que a notícia não foi publicada em outro canal.
"""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit
import zipfile
from xml.etree import ElementTree

try:  # pragma: no cover - caminho usado pelos scripts (src no sys.path)
    from clipping import canonical_url
    from gdelt_api import GdeltError, fetch_article_text, fetch_articles
except ImportError:  # pragma: no cover - import como pacote src.*
    from src.clipping import canonical_url
    from src.gdelt_api import GdeltError, fetch_article_text, fetch_articles

CONTRACT = "fecap-excerpt-channel-search/1.0.0"
MAX_DOCUMENT_BYTES = 10_000_000
MAX_DOCX_XML_BYTES = 20_000_000
DEFAULT_MAX_EXCERPTS = 5
MIN_EXCERPT_WORDS = 8
MAX_EXCERPT_WORDS = 25
QUERY_WORDS = 12
CONFIRM_OVERLAP = 0.8

_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# Frases de navegação/rodapé que não identificam a notícia.
_BOILERPLATE = (
    "clique aqui",
    "leia mais",
    "saiba mais",
    "todos os direitos reservados",
    "compartilhe",
    "assine",
    "cadastre-se",
    "politica de privacidade",
    "termos de uso",
)

_STOPWORDS = frozenset(
    "a o e de da do das dos em no na nos nas por pelo pela pelos pelas "
    "para com sem que se ao aos as os um uma uns umas foi foram ser "
    "sao era como mais muito ja tambem sobre entre apos durante".split()
)


class ExcerptSearchError(RuntimeError):
    pass


def _fold(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _words(value: str) -> list[str]:
    return re.findall(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ]+", value)


def read_document_text(path: Path) -> str:
    """Lê .docx/.txt/.md com a biblioteca padrão, com limites de tamanho."""
    if not path.is_file():
        raise ExcerptSearchError(f"documento não encontrado: {path}")
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ExcerptSearchError("documento excede o limite de leitura")
    suffix = path.suffix.casefold()
    if suffix in {".txt", ".md"}:
        return path.read_text(encoding="utf-8", errors="replace")
    if suffix != ".docx":
        raise ExcerptSearchError(
            "formato não suportado: use o Word (.docx) ou texto (.txt/.md)"
        )
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise ExcerptSearchError("documento Word excede o limite de leitura")
            xml = archive.read("word/document.xml")
    except (KeyError, zipfile.BadZipFile) as exc:
        raise ExcerptSearchError("arquivo .docx inválido") from exc
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ExcerptSearchError("documento Word com XML inválido") from exc
    paragraphs: list[str] = []
    for paragraph in root.iter(f"{_WORD_NS}p"):
        text = "".join(node.text or "" for node in paragraph.iter(f"{_WORD_NS}t"))
        text = " ".join(text.split())
        if text:
            paragraphs.append(text)
    return "\n".join(paragraphs)


def _sentences(text: str) -> list[str]:
    flat = " ".join(text.split())
    parts = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ö0-9\"“])", flat)
    return [part.strip(" \t\"“”") for part in parts if part.strip()]


def _excerpt_score(sentence: str) -> float:
    words = _words(sentence)
    folded = _fold(sentence)
    if any(marker in folded for marker in _BOILERPLATE):
        return -1.0
    if "http" in folded or "@" in sentence:
        return -1.0
    content = [w for w in words if _fold(w) not in _STOPWORDS and len(w) > 2]
    if len(content) < 5:
        return -1.0
    # Termos distintivos: nomes próprios, números e palavras longas raras
    # no próprio texto tornam a frase pesquisável sem ambiguidade.
    proper = sum(1 for w in words[1:] if w[:1].isupper())
    numbers = sum(1 for w in words if any(ch.isdigit() for ch in w))
    long_words = sum(1 for w in content if len(w) >= 9)
    return proper * 3.0 + numbers * 2.0 + long_words * 1.0 + len(content) / 10.0


def extract_excerpts(
    text: str, *, max_excerpts: int = DEFAULT_MAX_EXCERPTS
) -> list[str]:
    """Trechos representativos, determinísticos e espalhados pelo texto."""
    if max_excerpts < 1:
        raise ValueError("max_excerpts deve ser >= 1")
    scored: list[tuple[float, int, str]] = []
    seen: set[str] = set()
    for index, sentence in enumerate(_sentences(text)):
        words = _words(sentence)
        if not MIN_EXCERPT_WORDS <= len(words) <= MAX_EXCERPT_WORDS:
            continue
        key = _fold(sentence)
        if key in seen:
            continue
        seen.add(key)
        score = _excerpt_score(sentence)
        if score > 0:
            scored.append((score, index, sentence))
    if not scored:
        raise ExcerptSearchError(
            "nenhum trecho representativo encontrado no documento; "
            "confira se o Word contém o texto completo da notícia"
        )
    scored.sort(key=lambda item: (-item[0], item[1]))
    # Evita trechos quase iguais entre si (mesma frase com variação mínima).
    chosen: list[tuple[float, int, str]] = []
    for candidate in scored:
        words = {_fold(w) for w in _words(candidate[2]) if len(w) > 2}
        duplicate = False
        for _, _, other in chosen:
            other_words = {_fold(w) for w in _words(other) if len(w) > 2}
            union = words | other_words
            if union and len(words & other_words) / len(union) >= 0.7:
                duplicate = True
                break
        if not duplicate:
            chosen.append(candidate)
        if len(chosen) >= max_excerpts:
            break
    # Devolve na ordem em que aparecem no documento.
    chosen.sort(key=lambda item: item[1])
    return [sentence for _, _, sentence in chosen]


def build_query(excerpt: str) -> str:
    """Frase exata pesquisável: núcleo inicial do trecho, entre aspas."""
    words = _words(excerpt)
    core = " ".join(words[:QUERY_WORDS])
    return f'"{core}"'


def _overlap(excerpt: str, page_text: str) -> float:
    content = [
        _fold(w)
        for w in _words(excerpt)
        if _fold(w) not in _STOPWORDS and len(w) > 2
    ]
    if not content:
        return 0.0
    folded_page = _fold(page_text)
    found = sum(1 for word in set(content) if word in folded_page)
    return found / len(set(content))


def search_excerpts(
    excerpts: list[str],
    start: datetime,
    end: datetime,
    *,
    fetcher=fetch_articles,
    page_fetcher=fetch_article_text,
    max_records: int = 50,
    verify_pages: bool = True,
) -> dict:
    """Pesquisa cada trecho e agrupa canais encontrados, com evidência."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("datas devem possuir timezone")
    excerpt_results: list[dict] = []
    channels: dict[str, dict] = {}
    errors = 0
    for excerpt in excerpts:
        query = build_query(excerpt)
        result: dict = {
            "excerpt": excerpt,
            "query": query,
            "status": "not_found",
            "matches": [],
        }
        try:
            articles = fetcher(
                start, end, query=query, max_records=max_records
            )
        except GdeltError as exc:
            errors += 1
            result["status"] = "search_error"
            result["error_type"] = type(exc).__name__
            excerpt_results.append(result)
            continue
        seen_urls: set[str] = set()
        for article in articles:
            if not isinstance(article, dict):
                continue
            raw_url = str(article.get("url") or "").strip()
            title = " ".join(str(article.get("title") or "").split())
            if not raw_url or not title:
                continue
            try:
                url = canonical_url(raw_url)
            except ValueError:
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            domain = str(article.get("domain") or "").strip().lower()
            if not domain:
                domain = urlsplit(url).netloc.lower()
            if not domain:
                continue
            verification = "candidate"
            overlap = None
            if verify_pages:
                try:
                    page_text = page_fetcher(url)
                    overlap = round(_overlap(excerpt, page_text), 3)
                    verification = (
                        "confirmed" if overlap >= CONFIRM_OVERLAP else "candidate"
                    )
                except (GdeltError, OSError, ValueError):
                    verification = "candidate_unverified"
            match = {
                "channel": domain,
                "title": title,
                "url": url,
                "seen_date": str(article.get("seendate") or "").strip() or None,
                "verification": verification,
                "excerpt_overlap": overlap,
            }
            result["matches"].append(match)
            channel = channels.setdefault(
                domain,
                {
                    "channel": domain,
                    "articles": {},
                    "excerpts_matched": set(),
                    "confirmed": False,
                },
            )
            channel["articles"].setdefault(url, match)
            channel["excerpts_matched"].add(excerpt)
            if verification == "confirmed":
                channel["confirmed"] = True
        if result["matches"]:
            result["status"] = "found"
        excerpt_results.append(result)

    if excerpts and errors == len(excerpts):
        raise ExcerptSearchError(
            "a fonte pública falhou em todos os trechos; nenhum canal "
            "pode ser afirmado nem descartado"
        )

    channel_list = []
    for domain in sorted(channels):
        channel = channels[domain]
        channel_list.append(
            {
                "channel": domain,
                "status": "confirmed" if channel["confirmed"] else "candidate",
                "excerpts_matched": len(channel["excerpts_matched"]),
                "articles": [
                    channel["articles"][url] for url in sorted(channel["articles"])
                ],
            }
        )
    # Confirmados primeiro, depois quem casou mais trechos.
    channel_list.sort(
        key=lambda item: (
            item["status"] != "confirmed",
            -item["excerpts_matched"],
            item["channel"],
        )
    )
    return {
        "format": 1,
        "contract": CONTRACT,
        "provider": "GDELT DOC 2.0",
        "window": {
            "start": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "end": end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        },
        "excerpts": excerpt_results,
        "channels": channel_list,
        "counts": {
            "excerpts_searched": len(excerpts),
            "excerpts_found": sum(
                1 for item in excerpt_results if item["status"] == "found"
            ),
            "excerpts_not_found": sum(
                1 for item in excerpt_results if item["status"] == "not_found"
            ),
            "excerpts_error": errors,
            "channels_found": len(channel_list),
            "channels_confirmed": sum(
                1 for item in channel_list if item["status"] == "confirmed"
            ),
        },
        "credentials_persisted": False,
        "raw_response_persisted": False,
        "production_enabled": False,
    }


def document_fingerprint(text: str) -> str:
    return sha256(" ".join(text.split()).encode("utf-8")).hexdigest()
