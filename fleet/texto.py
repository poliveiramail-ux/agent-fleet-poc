"""Pequenas funções de texto partilhadas (pesquisa sem acentos)."""

from __future__ import annotations

import re
import unicodedata


def normalize(text: str) -> str:
    """Minúsculas e sem acentos, para "férias" encontrar "ferias"."""
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


STOPWORDS = {
    "que", "para", "com", "uma", "como", "por", "dos", "das", "nos", "nas", "the",
    "and", "sao", "ser", "tem", "mais", "seu", "sua", "seus", "suas", "este", "esta",
    "isso", "pelo", "pela", "quando", "onde", "qual", "quais", "deve", "pode",
    # English
    "for", "with", "that", "this", "from", "are", "can", "should", "when", "what", "which",
    "who", "its", "has", "have", "will", "into", "about", "not", "all", "any", "how", "also",
}


def tokens(text: str) -> set[str]:
    return {
        t for t in re.split(r"[^a-z0-9]+", normalize(text)) if len(t) > 2 and t not in STOPWORDS
    }


def texto_de(conteudo) -> str:
    """O texto de um conteúdo do ADK (as partes de texto, juntas)."""
    return " ".join(p.text for p in (conteudo.parts if conteudo else None) or [] if p.text).strip()
