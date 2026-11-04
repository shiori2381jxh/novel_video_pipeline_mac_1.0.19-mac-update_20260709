import pytest


def test_scrapers_expose_lexbor_parser():
    lexbor = pytest.importorskip("selectolax.lexbor")
    from app.scrapers import kakuyomu, legado, qingtian, syosetu

    assert kakuyomu.HTMLParser is lexbor.LexborHTMLParser
    assert legado.HTMLParser is lexbor.LexborHTMLParser
    assert qingtian.HTMLParser is lexbor.LexborHTMLParser
    assert syosetu.HTMLParser is lexbor.LexborHTMLParser
    assert lexbor.LexborHTMLParser("<p>本文</p>").css_first("p").text() == "本文"
