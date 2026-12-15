"""Gera a versão estática do Radar (para o GitHub Pages): copia a interface e exporta os dados em JSON.

A busca, os filtros e o painel passam a ser calculados no navegador (web/static-api.js),
com o mesmo comportamento da API do servidor local.
"""
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timedelta
from functools import cmp_to_key
from pathlib import Path

from . import config, db, eventos
from .processing import llm
from .processing.legal import STAGE_LABELS
from .processing.normalize import STOPWORDS

SITE_DAYS = int(os.environ.get("RADAR_SITE_DAYS", "90"))        # janela de notícias publicadas no site
SITE_MAX_ITEMS = int(os.environ.get("RADAR_SITE_MAX", "4000"))  # limite de notícias (sem contar duplicadas); ~2 KB cada no JSON
KEEP_DAYS = int(os.environ.get("RADAR_KEEP_DAYS", "200"))       # notícias mais antigas saem do banco
INICIO_PER_LIST = 30  # quantas notícias cada lista mostra de cara (mesmo "limit" das listas em web/app.js)

# o site só carrega os próprios arquivos; imagens das notícias podem vir de qualquer site https
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' https: data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'")

DROP = {"canonical_url", "title_norm", "image_origin", "outlet_domain", "source_type", "group_items", "lang"}


def _articles() -> list[dict]:
    since = db.iso(db.now_utc() - timedelta(days=SITE_DAYS))
    with db.session() as c:
        ids = [r[0] for r in c.execute(
            """SELECT id FROM articles WHERE is_duplicate=0 AND coalesce(published_at, collected_at) >= ?
               ORDER BY coalesce(published_at, collected_at) DESC LIMIT ?""", (since[:10], SITE_MAX_ITEMS))]
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        # duplicadas dos mesmos grupos entram para a lista "Mesma notícia e atualizações"
        rows = c.execute(
            db.ARTICLE_SELECT + f""" WHERE a.id IN ({marks}) OR (a.is_duplicate=1 AND a.group_id IN
            (SELECT group_id FROM articles WHERE id IN ({marks})))""", (*ids, *ids)).fetchall()
    out = []
    for r in rows:
        d = db._row_to_article(r)
        logo = d.get("image_origin") == "logo"
        for k in DROP:
            d.pop(k, None)
        if logo:  # logotipo da fonte: o site mostra inteiro, sem recortar
            d["image_logo"] = 1
        d["excerpt"] = (d.get("excerpt") or "")[:400]
        if not d.get("brasil"):  # só as brasileiras levam a marca (deixa o JSON menor)
            d.pop("brasil", None)
        if not d.get("erp_impact"):  # só as marcadas levam os detalhes (deixa o JSON menor)
            for k in ("erp_impact", "erp_docs", "erp_reason"):
                d.pop(k, None)
        out.append(d)
    return out


def _status(sources: list[dict]) -> dict:
    runs = db.runs(5)
    last_done = next((r for r in runs if r["finished_at"]), None)
    enabled = [s for s in sources if s["enabled"]]
    failing = [s for s in enabled if (s.get("consecutive_failures") or 0) > 0]
    if enabled and len(failing) >= max(3, len(enabled) // 2):
        health = "falhas"
    elif failing:
        health = "parcial"
    else:
        health = "ok"
    return {
        "running": False, "progress": None, "last_run": runs[0] if runs else None, "last_finished": last_done,
        "health": health,
        "failing_sources": [{"id": s["id"], "name": s["name"], "error": s.get("last_error")} for s in failing],
        "auto_update": True, "interval_min": config.INTERVAL_MIN, "scheduler_alive": True,
        "llm": llm.provider_name(),
    }


def export(out_dir: Path) -> dict:
    out_dir = Path(out_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "data").mkdir(parents=True)

    # interface: os mesmos arquivos do servidor local, com caminhos relativos e a API estática
    ver = {}
    for f in ("app.js", "styles.css", "static-api.js"):
        shutil.copy2(config.WEB_DIR / f, out_dir / f)
        # ?v=<hash do conteúdo>: quando o arquivo muda, o navegador e a Cloudflare buscam a versão nova
        # na hora, em vez de seguir com a cópia guardada em cache
        ver[f] = hashlib.sha256((config.WEB_DIR / f).read_bytes()).hexdigest()[:10]
    if (config.WEB_DIR / "logos").is_dir():  # logotipos das fontes (imagem padrão dos cards)
        shutil.copytree(config.WEB_DIR / "logos", out_dir / "static" / "logos")
    html = (config.WEB_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace('href="/static/styles.css"', f'href="styles.css?v={ver["styles.css"]}"')
    scripts = (f'<script src="static-api.js?v={ver["static-api.js"]}"></script>\n'
               f'<script src="app.js?v={ver["app.js"]}"></script>')
    csp = CSP
    own = _contador_url()
    if own:
        shutil.copy2(config.WEB_DIR / "contador.js", out_dir / "contador.js")
        # antes do app.js: a interface lê o endereço do contador nesta tag para mostrar o login
        scripts = f'<script src="contador.js" data-contador-url="{own}"></script>\n' + scripts
        csp = csp.replace("connect-src 'self'", f"connect-src 'self' {own}")
    html = html.replace('<script src="/static/app.js"></script>', scripts)
    html = html.replace('<meta charset="utf-8">',
                        f'<meta charset="utf-8">\n  <meta http-equiv="Content-Security-Policy" content="{csp}">\n'
                        '  <meta name="referrer" content="strict-origin-when-cross-origin">', 1)
    if "static-api.js" not in html or "Content-Security-Policy" not in html:
        raise RuntimeError("web/index.html mudou: não foi possível adaptar a página para a versão estática")
    (out_dir / "index.html").write_text(html, encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    sources = db.list_sources()
    now = db.now_utc()
    generated = db.iso(now)
    status = _status(sources)
    meta = {
        "categories": db.categories(),
        "sources": [{"id": s["id"], "name": s["name"], "category": s["category"]} for s in sources],
        "outlets": db.outlets(),
        "stages": STAGE_LABELS,
        "llm": llm.provider_name(),
        "interval_min": config.INTERVAL_MIN,
        "topic_terms": sorted(db.topic_terms()),
        "stopwords": sorted(STOPWORDS),
        "repo": os.environ.get("GITHUB_REPOSITORY", ""),
        "sources_total": sum(1 for s in sources if s["enabled"]),
        "sources_failing": sum(1 for s in sources if s["enabled"] and (s.get("consecutive_failures") or 0) > 0),
    }
    articles = _articles()
    _write(out_dir / "data" / "radar.json",
           {"generated_at": generated, "meta": meta, "status": status, "articles": articles})
    # versão leve para abrir o site na hora; o radar.json completo carrega em segundo plano
    first, counts = _inicio(articles, now)
    _write(out_dir / "data" / "inicio.json",
           {"generated_at": generated, "meta": meta, "status": status, "counts": counts, "articles": first})

    public_sources = [{k: v for k, v in s.items() if k not in ("etag", "last_modified")} for s in sources]
    runs = db.runs(50)
    for r in runs[:20]:
        r["logs"] = db.run_logs(r["id"])
    _write(out_dir / "data" / "fontes.json", {"generated_at": generated, "sources": public_sources, "runs": runs})
    ev = eventos.upcoming()
    _write(out_dir / "data" / "eventos.json", ev)
    _write(out_dir / "data" / "status.json", {"generated_at": generated})
    return {"articles": len(articles), "events": len(ev["events"]), "generated_at": generated}


def _pub_desc(a: dict, b: dict) -> int:
    """Mesma ordem de pubDesc em web/static-api.js: sem data por último, depois mais recente e maior id."""
    pa, pb = a.get("published_at") or "", b.get("published_at") or ""
    if bool(pa) != bool(pb):
        return -1 if pa else 1
    if pa != pb:
        return -1 if pa > pb else 1
    return b["id"] - a["id"]


def _inicio(articles: list[dict], generated: datetime) -> tuple[list[dict], dict]:
    """Escolhe as notícias que o painel e a primeira página de cada lista mostram (com as duplicadas dos
    mesmos grupos, para "Mesma notícia e atualizações") e os totais que o painel e as listas exibem.

    Para cada combinação de categoria x Portal ERP x Notícias Brasil entram as INICIO_PER_LIST mais recentes:
    assim a primeira página de qualquer lista sem busca sai igual à do arquivo completo."""
    order = cmp_to_key(_pub_desc)
    main = sorted((a for a in articles if not a.get("is_duplicate")), key=order)
    cats = ["todas"] + sorted({c for a in main for c in a.get("categories") or []})
    keep: set[int] = set()
    totals: dict[str, int] = {}
    for cat in cats:
        for erp in (0, 1):
            for br in (0, 1):
                pool = [a for a in main if (cat == "todas" or cat in (a.get("categories") or []))
                        and (not erp or a.get("erp_impact")) and (not br or a.get("brasil"))]
                totals[f"{cat}|{erp}|{br}"] = len(pool)
                keep.update(a["id"] for a in pool[:INICIO_PER_LIST])
    # painel: mais relevantes dos últimos 3 dias e oficiais dos últimos 7 (com folga)
    def since(days: int) -> str:
        return db.iso(generated - timedelta(days=days))
    recent3 = [a for a in main if (a.get("published_at") or "") >= since(3)]
    keep.update(a["id"] for a in sorted(recent3, key=lambda a: -(a.get("relevance") or 0))[:INICIO_PER_LIST])
    official7 = [a for a in main if a.get("official") and (a.get("published_at") or "") >= since(7)[:10]]
    keep.update(a["id"] for a in official7[:INICIO_PER_LIST])
    groups = {a["group_id"] for a in articles if a["id"] in keep and a.get("group_id")}
    first = [a for a in articles if a["id"] in keep or (a.get("group_id") and a["group_id"] in groups)]
    day2 = since(2)[:10]
    counts = {
        "per_list": INICIO_PER_LIST,
        "totals": totals,
        "by_category": {c: totals[f"{c}|0|0"] for c in cats if c != "todas"},
        "erp_total": totals["todas|1|0"],
        # para o painel contar "publicadas hoje" no fuso de quem abre o site
        "recent_pub": [a["published_at"] for a in main
                       if a.get("date_confirmed") and (a.get("published_at") or "")[:10] >= day2],
    }
    return first, counts


def _contador_url() -> str:
    """Endereço do contador próprio (ex.: https://contador.meudominio.com.br). Vazio = desligado."""
    url = os.environ.get("CONTADOR_URL", "").strip().rstrip("/")
    if url and not re.fullmatch(r"https://[a-z0-9.-]+\.[a-z]{2,}(:\d{2,5})?", url.lower()):
        print(f"CONTADOR_URL inválido ({url!r}); use só o endereço https, sem caminho. Contador próprio desligado")
        return ""
    return url.lower()


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def prune() -> None:
    """Mantém o banco enxuto entre execuções: notícias antigas e logs antigos saem.
    Itens velhos não voltam como novidade porque a coleta já descarta o que passou da janela de recência."""
    old = db.iso(db.now_utc() - timedelta(days=KEEP_DAYS))
    old_logs = db.iso(db.now_utc() - timedelta(days=30))
    with db.WRITE_LOCK, db.session() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM articles WHERE collected_at < ?", (old,))]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM articles_fts WHERE rowid IN ({marks})", chunk)
            c.execute(f"DELETE FROM article_analysis WHERE article_id IN ({marks})", chunk)
            c.execute(f"DELETE FROM article_categories WHERE article_id IN ({marks})", chunk)
            c.execute(f"DELETE FROM articles WHERE id IN ({marks})", chunk)
        c.execute("DELETE FROM article_groups WHERE id NOT IN (SELECT DISTINCT group_id FROM articles WHERE group_id IS NOT NULL)")
        c.execute("DELETE FROM seen_urls WHERE seen_at < ?", (old,))
        c.execute("DELETE FROM collection_logs WHERE started_at < ?", (old_logs,))
        c.execute("DELETE FROM collection_runs WHERE started_at < ? AND id NOT IN (SELECT DISTINCT run_id FROM collection_logs)", (old_logs,))
