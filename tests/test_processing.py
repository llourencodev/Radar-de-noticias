"""Testes do processamento (sem internet). Execute: python -m unittest discover tests"""
import unittest
from datetime import datetime, timezone

from app.collectors import rss
from app.processing import classify, dedup, erp, legal, origin, summarize
from app.processing.normalize import canonical_url, fts_query, norm_title, parse_any_date, parse_pt_date


class TestNormalize(unittest.TestCase):
    def test_canonical_remove_rastreamento(self):
        self.assertEqual(canonical_url("https://www.Site.com/a/?utm_source=x&id=2#top"), "https://site.com/a?id=2")

    def test_datas(self):
        dt, p = parse_pt_date("Publicado em 30/10/2026")
        self.assertEqual((dt.day, dt.month, p), (30, 10, "date"))
        dt, p = parse_pt_date("CONVÊNIO ICMS Nº 150, DE 10 DE OUTUBRO DE 2026")
        self.assertEqual((dt.day, dt.month, dt.year), (10, 10, 2026))
        dt, p = parse_any_date("Mon, 09 Nov 2026 13:00:00 GMT")
        self.assertEqual((dt.hour, p), (13, "datetime"))
        dt, _ = parse_any_date("2026-11-09T10:00:00-03:00")
        self.assertEqual(dt.hour, 13)

    def test_busca(self):
        q_and, q_or = fts_query("Nova Nota Técnica da NF-e")
        self.assertIn('"nf e"', q_and)
        self.assertNotIn("nova", q_and)
        self.assertIn('"c#"', fts_query("Atualização do C#")[0])


class TestClassificacao(unittest.TestCase):
    def test_categorias(self):
        cats = [c[0] for c in classify.classify("Receita publica Nota Técnica da NF-e sobre IBS e CBS", "", None, "rss")]
        self.assertIn("fiscal", cats)
        self.assertIn("reforma", cats)
        cats = [c[0] for c in classify.classify("Anthropic lança novo modelo Claude", "", None, "rss")]
        self.assertEqual(cats[0], "ia")

    def test_politica_fiscal_entra_em_fiscal(self):
        # fontes com filter=keywords (Agência Senado, Câmara, Agência Brasil) só olham o título
        for titulo in ["Senado aprova texto-base do ajuste fiscal com impacto de até R$ 56,1 bi",
                       "Câmara aprova pacote de corte de gastos",
                       "Governo propõe mudança no arcabouço fiscal",
                       "Haddad diz que meta fiscal será cumprida"]:
            cats = classify.classify(titulo, "", None, "rss", require_title=True)
            self.assertIn("fiscal", [c[0] for c in cats], titulo)
        cats = classify.classify("Apple lança iPhone com orçamento recorde de marketing", "", None, "rss",
                                 require_title=True)
        self.assertNotIn("fiscal", [c[0] for c in cats])

    def test_oficial(self):
        self.assertTrue(classify.is_official("gov.br", False))
        self.assertTrue(classify.is_official("www12.senado.leg.br", False))
        self.assertFalse(classify.is_official("g1.globo.com", False))


class TestLegal(unittest.TestCase):
    def test_proposta_nunca_vigente(self):
        r = legal.analyze("Câmara aprova projeto de lei que altera o ICMS", "", official=True)
        self.assertEqual(r["legal_stage"], "projeto_de_lei")
        r = legal.analyze("Nova regra do ICMS já está em vigor, diz jornal", "", official=False)
        self.assertNotEqual(r["legal_stage"], "norma_em_vigor")

    def test_consulta_publica(self):
        r = legal.analyze("Receita Federal abre consulta pública sobre instrução normativa", "", official=True)
        self.assertEqual(r["legal_stage"], "consulta_publica")

    def test_publicada(self):
        r = legal.analyze("Publicada Nota Técnica 2025.002 v1.10", "", official=True)
        self.assertEqual(r["legal_stage"], "norma_publicada")
        self.assertIn("Nota Técnica 2025.002 v1.10", r["legal_refs"])


class TestDuplicidade(unittest.TestCase):
    def test_duplicada_e_atualizacao(self):
        recent = [{"id": 1, "title_norm": norm_title("Publicada Nota Técnica 2025.002 v1.10 da NF-e"), "group_id": 1}]
        d = dedup.decide(norm_title("Publicada a Nota Técnica 2025.002 v1.10 da NF-e"), recent)
        self.assertTrue(d["is_duplicate"])
        d = dedup.decide(norm_title("Publicada Nota Técnica 2025.002 v1.20 da NF-e"), recent)
        self.assertTrue(d["is_update"])
        d = dedup.decide(norm_title("OpenAI anuncia novo modelo de raciocínio"), recent)
        self.assertIsNone(d["match"])


class TestResumo(unittest.TestCase):
    def test_extrativo_usa_frases_da_fonte(self):
        text = ("A Receita Federal publicou nesta segunda-feira a Instrução Normativa que altera a EFD-Reinf. "
                "A mudança passa a valer em 1º de janeiro de 2027 para todas as empresas. "
                "Segundo o órgão, o leiaute será divulgado no portal do SPED nas próximas semanas.")
        s, pts = summarize.extractive("Receita altera EFD-Reinf", text)
        for frase in s.split(". "):
            self.assertIn(frase.strip(". "), text)
        self.assertTrue(summarize.find_terms("EFD-Reinf e SPED"))
        self.assertTrue(summarize.impacts("nova nota técnica altera leiaute da NF-e", ["fiscal"]))


class TestErp(unittest.TestCase):
    def test_marca_mudancas_que_exigem_ajuste_no_erp(self):
        for title, body in [
            ("Publicada a NT 2025.002 v1.30 da NF-e", ""),
            ("Ajuste SINIEF 49/25", ""),
            ("CT-e: SEFAZ publica novo leiaute do evento de comprovante de entrega", ""),
            ("EFD-Reinf: nova versão do leiaute entra em produção", ""),
            ("Empresas precisam adequar o ERP para IBS e CBS na nota fiscal", ""),
            ("Reforma tributária: o que muda para o varejo", "Empresas devem ajustar o ERP para destacar IBS e CBS na NF-e."),
        ]:
            self.assertTrue(erp.analyze(title, body)["erp_impact"], title)
        self.assertIn("NF-e", erp.analyze("Publicada a NT 2025.002 v1.30 da NF-e")["erp_docs"])

    def test_nao_marca_noticias_sem_mudanca_tecnica(self):
        for title, body in [
            ("Receita Federal divulga arrecadação de outubro", "Os sistemas da Receita registraram nova alta."),
            ("Nota Fiscal Paulista sorteia prêmios", ""),
            ("Senado aprova PLP 108 da reforma tributária", "IBS, CBS e Comitê Gestor."),
            ("Microsoft lança nova versão do Windows", "software"),
        ]:
            self.assertFalse(erp.analyze(title, body)["erp_impact"], title)


class TestAcbr(unittest.TestCase):
    def test_titulo_do_commit(self):
        t = rss.commit_title("12/11/2026 -- ACBrNFe.Classes -- [*] ACBR-10195 - Alterado o tipo da propriedade "
                             "vUnComLiq para Double. Por: Fulano de Tal\n View Changes")
        self.assertEqual(t, "ACBrNFe.Classes: ACBR-10195 - Alterado o tipo da propriedade vUnComLiq para Double")
        self.assertEqual(rss.commit_title("11/11/2026 [+] Pacote de instalação do NFeABI. Por: Fulano"),
                         "Novo: Pacote de instalação do NFeABI")

    def test_categoria(self):
        cats = classify.classify("ACBrLib: nova versão com suporte à NFS-e nacional", "", None, "rss",
                                 require_title=True)
        self.assertIn("acbr", [c[0] for c in cats])


if __name__ == "__main__":
    unittest.main()


class TestOrigemBrasil(unittest.TestCase):
    def test_noticias_brasil(self):
        self.assertTrue(origin.is_brazilian("g1.globo.com.br", "pt"))
        self.assertTrue(origin.is_brazilian("gov.br", "?", None))
        self.assertTrue(origin.is_brazilian("jota.info", "pt", "jota"))              # fonte marcada BR
        self.assertTrue(origin.is_brazilian("exame.com", "pt", "busca-ia-bing"))     # busca: texto em português
        self.assertTrue(origin.is_brazilian("sourceforge.net", "en", "acbr-svn"))    # Projeto ACBr é brasileiro
        self.assertFalse(origin.is_brazilian("techcrunch.com", "en", "techcrunch"))
        self.assertFalse(origin.is_brazilian("openai.com", "pt", "openai"))          # fonte estrangeira
        self.assertFalse(origin.is_brazilian("publico.pt", "pt", "busca-ia-bing"))   # Portugal
        self.assertFalse(origin.is_brazilian("theverge.com", "en", "busca-ia-modelos"))
        self.assertFalse(origin.is_brazilian(None, "?", None))


def src_image(_):
    import json
    from pathlib import Path
    src = next(s for s in json.loads(Path("config/sources.json").read_text(encoding="utf-8"))
               if s["id"] == "portal-nfe-notas-tecnicas")
    return src["options"]["image"]


class TestNotasTecnicasPortalNFe(unittest.TestCase):
    """Lista de Notas Técnicas do Portal da NF-e: título, ementa, data e notas distintas sem virar duplicata."""
    HTML = """<html><body><div id="topo" style="background: url('imagens/topo_nfe.jpg') no-repeat"></div>
    <div id="conteudo"><h2>Documentos vigentes</h2>
    <p><a href="exibirArquivo.aspx?conteudo=AAA1=">Nota Técnica 2026.010 v.1.10 - Publicada em 07/12/2026</a><br/>
    Divulga modelo do Danfe(modelo 55) pra RTC</p>
    <p><a href="exibirArquivo.aspx?conteudo=AAA2="><span>Nota Técnica 2026.008 v1.02</span> - Publicada em 02/12/2026</a>
    <br/>Divulga a criação de campos para o valor líquido do produto</p>
    <div><a href="exibirArquivo.aspx?conteudo=AAA3=">Nota Técnica 2026.006 v1.02 - Publicada em 02/12/2026</a></div>
    <div>Divulga especificação técnica para vinculação entre NF-e e transação financeira sujeita ao split payment</div>
    <p><a href="informe.aspx?x=1">Outro link</a></p><img src="imagens/icone_cte.gif">
    </div></body></html>"""

    def _fetch(self):
        import json
        from pathlib import Path
        from unittest import mock
        from app import http
        from app.collectors import html
        src = next(s for s in json.loads(Path("config/sources.json").read_text(encoding="utf-8"))
                   if s["id"] == "portal-nfe-notas-tecnicas")
        resp = mock.Mock(status_code=200, text=self.HTML, url=src["url"])
        with mock.patch.object(http, "get", return_value=resp), \
                mock.patch.object(http, "allowed_by_robots", return_value=True):
            return html.fetch(src)

    def test_lista(self):
        res = self._fetch()
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.items), 3)
        a, b, c = res.items
        self.assertEqual(a.title, "Nota Técnica 2026.010 v.1.10 – Divulga modelo do Danfe(modelo 55) pra RTC")
        self.assertEqual((a.published.day, a.published.month, a.published.year), (7, 12, 2026))
        self.assertTrue(a.url.endswith("exibirArquivo.aspx?conteudo=AAA1="))
        self.assertIn("valor líquido", b.title)
        self.assertNotIn("Publicada", b.title)
        self.assertIn("split payment", c.excerpt)
        self.assertTrue(erp.analyze(a.title, a.excerpt)["erp_impact"])
        # sem imagem própria (o link é um PDF): a imagem padrão vem da opção "image" da fonte
        self.assertIsNone(a.image_url)
        img = src_image(self)
        self.assertEqual(img, "static/logos/nfe.png")
        from pathlib import Path
        self.assertTrue((Path("web") / img.removeprefix("static/")).is_file())

    def test_notas_diferentes_nao_sao_duplicatas(self):
        recent = [{"id": 1, "title_norm": norm_title("Nota Técnica 2026.006 v1.02"), "group_id": 1}]
        d = dedup.decide(norm_title("Nota Técnica 2026.008 v1.02"), recent)
        self.assertIsNone(d["match"])
        recent = [{"id": 1, "title_norm": norm_title("Nota Técnica 2025.002 v1.50 – Leiautes da RTC"), "group_id": 1}]
        d = dedup.decide(norm_title("Nota Técnica 2025.002 v1.60 – Leiautes da RTC"), recent)
        self.assertTrue(d["is_update"])


class TestPeriodoComDataSemHora(unittest.TestCase):
    """Itens só com o dia ("2026-12-07") precisam entrar em "24 horas" e "Hoje"."""

    def test_dia_local_do_inicio(self):
        from datetime import timedelta
        from app import db
        agora = db.now_utc()
        inicio = (agora - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        dia, inteiros = db._from_day(inicio)
        self.assertTrue(inteiros)
        self.assertEqual(dia, (agora - timedelta(hours=24)).astimezone(db.LOCAL_TZ).date().isoformat())
        self.assertFalse(db._from_day((agora - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))[1])
        self.assertEqual(db._from_day("2026-12-01"), ("2026-12-01", True))


class TestLogoFonteHTML(unittest.TestCase):
    def test_logo_no_estilo(self):
        from bs4 import BeautifulSoup
        from app.collectors import html
        soup = BeautifulSoup("<div style=\"background:url('imagens/topo_nfe.jpg')\"></div>", "html.parser")
        self.assertEqual(html.find_logo(soup, "https://x.gov.br/portal/a.aspx", r"topo"),
                         "https://x.gov.br/portal/imagens/topo_nfe.jpg")


class TestPortalERP(unittest.TestCase):
    """Lista de notícias do Portal ERP (sem RSS): título do cabeçalho, data "11 de dez. de 2026" e categorias."""
    HTML = """<html><body><nav><a href="/br/noticias">Notícias</a><a href="/br/noticias?page=2">2</a></nav><main>
    <a href="/br/noticia/thomson-reuters-lanca-legal-tax-360-para-advogados-simularem-impactos-da-reforma-tributaria">
      <div><img src="/img/a.jpg" alt="x"><span>Gestão Fiscal e Tributária</span></div>
      <div><h3>Thomson Reuters apresenta Legal Tax 360 para advogados simularem impactos da reforma tributária</h3>
      <p>Recurso analisa arquivos XML e SPED de clientes para modelar cenários de CBS e IBS até 2033</p>
      <span>11 de dez. de 2026</span><span>5 min</span></div></a>
    <a href="/br/noticia/claranet-lanca-no-brasil-plataforma-de-agentes-de-ia-para-operacoes-de-ti">
      <div><span>Inteligência Artificial</span></div>
      <div><h3>Claranet lança no Brasil plataforma de agentes de IA para operações de TI</h3>
      <span>10 de dez. de 2026</span></div></a>
    <a href="/mx/noticia/pagos-digitales-en-mexico">Pagos digitales en México: el mayor reto</a>
    </main></body></html>"""

    def test_lista(self):
        import json
        from pathlib import Path
        from unittest import mock
        from app import http
        from app.collectors import html
        src = next(s for s in json.loads(Path("config/sources.json").read_text(encoding="utf-8"))
                   if s["id"] == "portal-erp")
        resp = mock.Mock(status_code=200, text=self.HTML, url=src["url"])
        with mock.patch.object(http, "get", return_value=resp), \
                mock.patch.object(http, "allowed_by_robots", return_value=True):
            res = html.fetch(src)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.items), 2)  # só a edição brasileira (/br/noticia/...)
        a, b = res.items
        self.assertTrue(a.title.startswith("Thomson Reuters apresenta Legal Tax 360"))
        self.assertEqual((a.published.day, a.published.month, a.published.year), (11, 12, 2026))
        self.assertEqual(b.published.day, 10)
        from app import scheduler
        # aba própria "Portal ERP" e, quando o assunto é claro, também a aba do assunto (que fica como principal)
        cats_a = [c[0] for c in scheduler.categories_for(src, a.title, "")]
        self.assertEqual(cats_a[0], "reforma")
        self.assertIn("portalerp", cats_a)
        cats_b = [c[0] for c in scheduler.categories_for(src, b.title, "")]
        self.assertEqual(cats_b[0], "ia")
        self.assertIn("portalerp", cats_b)
        # sem assunto claro: só a aba do Portal ERP
        self.assertEqual([c[0] for c in scheduler.categories_for(src, "TOTVS passa por reestruturação interna", "")],
                         ["portalerp"])

    def test_data_abreviada(self):
        dt, prec = parse_pt_date("11 de dez. de 2026")
        self.assertEqual((dt.day, dt.month, dt.year, prec), (11, 12, 2026, "date"))


class TestIntervaloColeta(unittest.TestCase):
    """Fontes comuns a cada 30 min, Reforma Tributária a cada 15; buscas mais espaçadas para não serem bloqueadas."""

    def test_intervalos(self):
        from datetime import datetime
        from app import config, scheduler
        self.assertEqual(config.INTERVAL_MIN, 30)

        def minutos(src):
            return round((datetime.fromisoformat(scheduler._next_run(src, 0).replace("Z", "+00:00"))
                          - datetime.now(timezone.utc)).total_seconds() / 60)
        self.assertEqual(minutos({"type": "html"}), 30)
        self.assertEqual(minutos({"type": "search"}), config.SEARCH_INTERVAL_MIN)
        self.assertEqual(minutos({"type": "rss", "interval_min": 15}), 15)
        self.assertEqual(minutos({"type": "rss", "category": "reforma"}), 15)
        self.assertEqual(minutos({"type": "search", "category": "reforma"}), 30)


class TestSiteLeve(unittest.TestCase):
    """data/inicio.json: a primeira página de cada lista sai igual à do arquivo completo."""

    def test_primeira_pagina_e_totais(self):
        import random
        from datetime import timedelta
        from app import static_site
        rnd = random.Random(7)
        agora = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
        cats = ["fiscal", "reforma", "ia", "acbr"]
        arts = []
        for i in range(1, 801):
            pub = agora - timedelta(minutes=rnd.randint(0, 60 * 24 * 60))
            a = {"id": i, "group_id": i if i % 7 else i - 1, "is_duplicate": int(i % 7 == 0),
                 "categories": rnd.sample(cats, rnd.choice([1, 2])), "relevance": rnd.random() * 50,
                 "official": int(rnd.random() < .1), "date_confirmed": 1,
                 "published_at": None if i % 31 == 0 else pub.strftime("%Y-%m-%dT%H:%M:%SZ")}
            if rnd.random() < .3:
                a["brasil"] = 1
            if rnd.random() < .1:
                a["erp_impact"] = 1
            arts.append(a)
        first, counts = static_site._inicio(arts, agora)
        ids = {a["id"] for a in first}
        principais = sorted((a for a in arts if not a["is_duplicate"]), key=static_site.cmp_to_key(static_site._pub_desc))
        self.assertLess(len(first), len(arts))
        for cat in ["todas"] + cats:
            for erp_ in (0, 1):
                for br in (0, 1):
                    pool = [a for a in principais if (cat == "todas" or cat in a["categories"])
                            and (not erp_ or a.get("erp_impact")) and (not br or a.get("brasil"))]
                    self.assertEqual(counts["totals"][f"{cat}|{erp_}|{br}"], len(pool))
                    self.assertTrue({a["id"] for a in pool[:30]} <= ids, (cat, erp_, br))
        # duplicadas dos grupos mostrados vêm junto ("Mesma notícia e atualizações")
        grupos = {a["group_id"] for a in first}
        self.assertTrue(all(a["id"] in ids for a in arts if a["group_id"] in grupos))
        self.assertEqual(counts["by_category"]["ia"], counts["totals"]["ia|0|0"])
