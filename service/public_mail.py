"""Mail providers anyone can open an address at, in any country, and the domain an
organisation really owns. One list for every check that asks "is this the person's own
organisation?": a provider missing from it would make everyone who uses it a colleague.
"""
from __future__ import annotations

_PROVIDERS = frozenset("""
    gmail.com googlemail.com icloud.com me.com mac.com msn.com aol.com proton.me protonmail.com pm.me
    mail.com zoho.com zohomail.com fastmail.com fastmail.fm hey.com tutanota.com tuta.com posteo.de mailbox.org
    att.net verizon.net sbcglobal.net bellsouth.net cox.net comcast.net charter.net earthlink.net
    rogers.com shaw.ca bell.net sympatico.ca telus.net videotron.ca
    btinternet.com sky.com virginmedia.com talktalk.net ntlworld.com blueyonder.co.uk eircom.net
    bigpond.com bigpond.net.au optusnet.com.au xtra.co.nz
    web.de t-online.de freenet.de arcor.de email.de bluewin.ch a1.net
    orange.fr wanadoo.fr free.fr sfr.fr laposte.net bbox.fr neuf.fr telenet.be skynet.be
    ziggo.nl kpnmail.nl planet.nl xs4all.nl home.nl telefonica.net terra.es sapo.pt
    libero.it virgilio.it tiscali.it alice.it tin.it
    telia.com online.no tdcadsl.dk wp.pl o2.pl onet.pl interia.pl seznam.cz centrum.cz freemail.hu abv.bg
    mail.ru bk.ru inbox.ru list.ru rambler.ru ukr.net i.ua
    qq.com foxmail.com 163.com 126.com yeah.net sina.com sina.cn sohu.com aliyun.com
    naver.com daum.net hanmail.net kakao.com nate.com docomo.ne.jp ezweb.ne.jp softbank.ne.jp nifty.com
    rediffmail.com rediff.com uol.com.br bol.com.br terra.com.br ig.com.br globo.com walla.co.il walla.com
""".split())
# Sold under many countries' domains: yahoo.co.jp, hotmail.fr, outlook.de, live.nl, gmx.at.
_WORLDWIDE = frozenset({"yahoo", "ymail", "rocketmail", "hotmail", "outlook", "live", "gmx", "yandex"})


def is_public_mail(domain: str) -> bool:
    domain = (domain or "").strip().lower().rstrip(".")
    if domain in _PROVIDERS:
        return True
    brand, _, rest = domain.partition(".")
    ending = rest.split(".")
    return brand in _WORLDWIDE and (
        rest in ("com", "net") or (len(ending[-1]) == 2 and (len(ending) == 1 or ending[:-1] in (["co"], ["com"]))))


def organisation_domain(address: str) -> str:
    """The domain the organisation behind an address or host registered ("example.ac.uk" for
    ana@cs.example.ac.uk), or "" for a public provider, a shared host, or a country's own
    suffix: "ac.uk" is every university in the country, not the person's."""
    from service.mail_auth import _is_hosted, _is_registry_suffix
    labels = [x for x in (address or "").rpartition("@")[2].strip().lower().rstrip(".").split(".") if x]
    size = 3 if _is_registry_suffix(".".join(labels[-2:])) else 2
    domain = ".".join(labels[-size:])
    if len(labels) < size or is_public_mail(domain) or _is_hosted(domain):
        return ""
    return domain
