"""Mail server discovery: presets, the three config sources, hostile input and manual entry.

No network: every fetch goes through httpx.MockTransport and name resolution is faked.
"""
from __future__ import annotations

import asyncio
import dataclasses

import httpx
import pytest

from service.providers.mail import autoconfig as ac

PUBLIC = ["93.184.216.34"]


def run(coro):
    return asyncio.run(coro)


def config(imap="""<incomingServer type="imap"><hostname>imap.example.org</hostname><port>993</port>
    <socketType>SSL</socketType><authentication>password-cleartext</authentication>
    <username>%EMAILADDRESS%</username></incomingServer>""",
           smtp="""<outgoingServer type="smtp"><hostname>smtp.example.org</hostname><port>465</port>
    <socketType>SSL</socketType><authentication>password-cleartext</authentication>
    <username>%EMAILADDRESS%</username></outgoingServer>""",
           extra="") -> bytes:
    return (
        f'<?xml version="1.0"?><clientConfig version="1.1"><emailProvider id="example.org">'
        f"{imap}{smtp}{extra}</emailProvider></clientConfig>"
    ).encode()


def server(kind, host, port, socket="SSL", auth="password-cleartext", username="%EMAILADDRESS%"):
    tag, type_name = ("incomingServer", "imap") if kind == "imap" else ("outgoingServer", "smtp")
    return (
        f'<{tag} type="{type_name}"><hostname>{host}</hostname><port>{port}</port>'
        f"<socketType>{socket}</socketType><authentication>{auth}</authentication>"
        f"<username>{username}</username></{tag}>"
    )


class Net:
    """A MockTransport with a log of what was asked for."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.log: list[httpx.Request] = []

    def handler(self, request):
        self.log.append(request)
        route = self.routes.get(str(request.url))
        if route is None:
            return httpx.Response(404)
        if callable(route):
            return route(request)
        status, body, *rest = route
        return httpx.Response(status, content=body, headers=rest[0] if rest else None)

    def client(self, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler), **kwargs)

    @property
    def urls(self):
        return [str(r.url) for r in self.log]


@pytest.fixture(autouse=True)
def resolver(monkeypatch):
    table = {}

    async def fake(host):
        return table.get(host, PUBLIC)

    monkeypatch.setattr(ac, "_resolve", fake)
    return table


def discover(address, net):
    async def go():
        async with net.client() as client:
            return await ac.discover(address, client=client)

    return run(go())


A = "https://autoconfig.example.org/mail/config-v1.1.xml"
W = "https://example.org/.well-known/autoconfig/mail/config-v1.1.xml"
M = "https://autoconfig.thunderbird.net/v1.1/example.org"


# --- presets -------------------------------------------------------------------------------


def test_gmail_preset():
    s = ac.preset("Someone@GMail.com")
    assert s.imap == ac.Server("imap.gmail.com", 993, "tls")
    assert s.smtp == ac.Server("smtp.gmail.com", 465, "tls")
    assert s.sent_copy == "server" and s.source == "preset"
    assert s.username == "Someone@gmail.com"
    assert "2-Step" in s.hint and s.help_url.startswith("https://")


def test_icloud_and_proton_presets():
    s = ac.preset("a@me.com")
    assert s.imap == ac.Server("imap.mail.me.com", 993, "tls")
    assert s.smtp == ac.Server("smtp.mail.me.com", 587, "starttls")
    assert s.sent_copy == "append" and "app-specific password" in s.hint
    for domain in ("proton.me", "protonmail.com", "pm.me"):
        p = ac.preset(f"a@{domain}")
        assert p.imap == ac.Server("127.0.0.1", 1143, "starttls")
        assert p.smtp == ac.Server("127.0.0.1", 1025, "starttls")
        assert "Bridge" in p.hint


@pytest.mark.parametrize(
    "domain", ["yahoo.com", "aol.com", "fastmail.com", "fastmail.fm", "gmx.net", "web.de",
              "zoho.com", "mailbox.org", "icloud.com", "mac.com", "googlemail.com"],
)
def test_other_presets_have_encrypted_servers(domain):
    s = ac.preset(f"a@{domain}")
    assert s is not None and s.imap.security in ("tls", "starttls") and s.smtp.security in ("tls", "starttls")


def test_preset_unknown_or_bad_address():
    assert ac.preset("a@example.org") is None
    assert ac.preset("not an address") is None
    assert ac.preset("") is None
    assert ac.preset(None) is None


def test_settings_are_frozen():
    s = ac.preset("a@gmail.com")
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.username = "x"


# --- refused -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address", ["a@outlook.com", "a@Hotmail.com", "a@live.com", "a@msn.com", "a@hotmail.co.uk",
                "a@live.fr", "a@outlook.com.au", "a@outlook.de"],
)
def test_microsoft_refused(address):
    assert "password" in ac.refused(address)


@pytest.mark.parametrize("address", ["a@gmail.com", "a@example.org", "a@live.example.org", "nonsense", ""])
def test_not_refused(address):
    assert ac.refused(address) == ""


def test_discover_skips_refused_domain():
    net = Net()
    assert discover("a@outlook.com", net) is None
    assert net.log == []


def test_discover_preset_first_makes_no_request():
    net = Net({A: (200, config())})
    assert discover("a@gmail.com", net).source == "preset"
    assert net.log == []


# --- sources and order ---------------------------------------------------------------------


def test_autoconfig_host_first_and_wins():
    net = Net({A: (200, config()), W: (200, config()), M: (200, config())})
    s = discover("a@example.org", net)
    assert s.source == "domain"
    assert s.imap == ac.Server("imap.example.org", 993, "tls")
    assert s.smtp == ac.Server("smtp.example.org", 465, "tls")
    assert s.username == "a@example.org" and s.sent_copy == "append" and s.hint == ""
    assert net.urls == [A]


def test_well_known_second():
    net = Net({W: (200, config())})
    assert discover("a@example.org", net).source == "domain"
    assert net.urls == [A, W]


def test_ispdb_last():
    net = Net({M: (200, config())})
    assert discover("a@example.org", net).source == "ispdb"
    assert net.urls == [A, W, M]


def test_nothing_found():
    assert discover("a@example.org", Net()) is None


def test_only_the_domain_is_sent():
    net = Net({M: (200, config())})
    discover("secret.person+tag@example.org", net)
    for request in net.log:
        text = str(request.url) + repr(dict(request.headers)) + request.content.decode()
        assert "secret" not in text and "person" not in text and "@" not in text
        assert request.method == "GET" and request.url.scheme == "https"


def test_invalid_address_no_request():
    net = Net()
    for bad in ("nope", "a@localhost", "a@10.0.0.1", "a@example", "@example.org", ""):
        assert discover(bad, net) is None
    assert net.log == []


def test_idn_domain_is_sent_as_punycode():
    net = Net()
    discover("a@bücher.example", net)
    assert net.urls[0] == "https://autoconfig.xn--bcher-kva.example/mail/config-v1.1.xml"


def test_a_domain_is_never_looked_up_as_another_one():
    net = Net()
    discover("a@faß.example", net)
    assert net.urls[0] == "https://autoconfig.xn--fa-hia.example/mail/config-v1.1.xml"


def test_idn_domain_ispdb_and_substitution():
    body = config(imap=server("imap", "mail.%EMAILDOMAIN%", 993), smtp=server("smtp", "mail.%EMAILDOMAIN%", 465))
    net = Net({"https://autoconfig.xn--bcher-kva.example/mail/config-v1.1.xml": (200, body)})
    s = discover("a@BÜCHER.example", net)
    assert s.imap.host == "mail.xn--bcher-kva.example" and s.hint == ""


def test_non_200_is_a_miss():
    net = Net({A: (500, config()), W: (403, config()), M: (200, config())})
    assert discover("a@example.org", net).source == "ispdb"


def test_transport_error_is_a_miss():
    def boom(request):
        raise httpx.ConnectError("no route")

    net = Net({A: boom, W: boom, M: (200, config())})
    assert discover("a@example.org", net).source == "ispdb"


def test_default_client_is_created_and_closed(monkeypatch):
    made = []
    real = httpx.AsyncClient

    def factory(**kwargs):
        client = real(transport=httpx.MockTransport(lambda r: httpx.Response(404)), **kwargs)
        made.append((client, kwargs))
        return client

    monkeypatch.setattr(ac.httpx, "AsyncClient", factory)
    assert run(ac.discover("a@example.org")) is None
    assert made[0][0].is_closed
    assert made[0][1]["follow_redirects"] is False


# --- parsing -------------------------------------------------------------------------------


def test_ssl_preferred_over_earlier_starttls():
    body = config(
        imap=server("imap", "imap.example.org", 143, "STARTTLS") + server("imap", "imap.example.org", 993, "SSL"),
        smtp=server("smtp", "smtp.example.org", 587, "STARTTLS") + server("smtp", "smtp.example.org", 465, "SSL"),
    )
    s = discover("a@example.org", Net({A: (200, body)}))
    assert (s.imap.port, s.imap.security, s.smtp.port, s.smtp.security) == (993, "tls", 465, "tls")


def test_starttls_when_no_ssl_and_encrypted_password():
    body = config(
        imap=server("imap", "imap.example.org", 143, "STARTTLS", "password-encrypted"),
        smtp=server("smtp", "smtp.example.org", 587, "STARTTLS"),
    )
    s = discover("a@example.org", Net({A: (200, body)}))
    assert (s.imap.security, s.smtp.security, s.smtp.port) == ("starttls", "starttls", 587)


def test_plain_sockets_refused():
    body = config(imap=server("imap", "imap.example.org", 143, "plain"), smtp=server("smtp", "smtp.example.org", 25, "plain"))
    assert discover("a@example.org", Net({A: (200, body)})) is None


def test_plain_smtp_only_refuses_whole_config():
    body = config(smtp=server("smtp", "smtp.example.org", 25, "plain"))
    assert discover("a@example.org", Net({A: (200, body)})) is None


def test_oauth_only_returns_none():
    body = config(
        imap=server("imap", "imap.example.org", 993, auth="OAuth2"),
        smtp=server("smtp", "smtp.example.org", 465, auth="OAuth2"),
    )
    net = Net({A: (200, body), W: (200, body), M: (200, body)})
    assert discover("a@example.org", net) is None


def test_password_server_chosen_over_oauth_one():
    body = config(
        imap=server("imap", "oauth.example.org", 993, auth="OAuth2") + server("imap", "imap.example.org", 993),
    )
    assert discover("a@example.org", Net({A: (200, body)})).imap.host == "imap.example.org"


def test_multiple_authentication_elements():
    imap = server("imap", "imap.example.org", 993, auth="OAuth2").replace(
        "</authentication>", "</authentication><authentication>password-cleartext</authentication>"
    )
    assert discover("a@example.org", Net({A: (200, config(imap=imap))})) is not None


def test_placeholders():
    body = config(
        imap=server("imap", "imap.%EMAILDOMAIN%", 993, username="%EMAILLOCALPART%"),
        smtp=server("smtp", "smtp.%EMAILDOMAIN%", 465, username="%EMAILADDRESS%"),
    )
    s = discover("Jo.Doe@example.org", Net({A: (200, body)}))
    assert s.imap.host == "imap.example.org" and s.username == "Jo.Doe"


def test_local_part_never_goes_into_a_hostname():
    body = config(imap=server("imap", "%EMAILLOCALPART%.example.org", 993))
    assert discover("a@example.org", Net({A: (200, body)})) is None


def test_unknown_placeholder_rejected():
    body = config(imap=server("imap", "imap.example.org", 993, username="%NOPE%"))
    assert discover("a@example.org", Net({A: (200, body)})) is None
    body = config(imap=server("imap", "%NOPE%.example.org", 993))
    assert discover("a@example.org", Net({A: (200, body)})) is None


def test_empty_username_falls_back_to_address():
    body = config(imap=server("imap", "imap.example.org", 993, username=""))
    assert discover("a@example.org", Net({A: (200, body)})).username == "a@example.org"


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "10.0.0.1", "[::1]", "localhost", "mail.local", "mail.internal", "mail", "bad_host.example.org",
             "-x.example.org", "mail..example.org", "mail.example.org:993", "http://mail.example.org", "a b.example.org",
             "", "1.2.3.4", ("a" * 64) + ".example.org"],
)
def test_bad_hosts_rejected(host):
    body = config(imap=server("imap", host, 993))
    assert discover("a@example.org", Net({A: (200, body)})) is None


@pytest.mark.parametrize("port", ["0", "65536", "-1", "abc", "", "99999999", "1.5", " "])
def test_bad_ports_rejected(port):
    body = config(smtp=server("smtp", "smtp.example.org", port))
    assert discover("a@example.org", Net({A: (200, body)})) is None


def test_bad_candidate_skipped_good_one_used():
    body = config(imap=server("imap", "127.0.0.1", 993) + server("imap", "imap.example.org", 993))
    assert discover("a@example.org", Net({A: (200, body)})).imap.host == "imap.example.org"


def test_hosted_mail_names_the_outside_servers():
    body = config(imap=server("imap", "imap.hosting.test", 993), smtp=server("smtp", "smtp.hosting.test", 465))
    s = discover("a@example.org", Net({A: (200, body)}))
    assert ac.outside("a@example.org", s) == ("imap.hosting.test", "smtp.hosting.test")


def test_one_foreign_host_is_named_alone():
    body = config(smtp=server("smtp", "smtp.hosting.test", 465))
    s = discover("a@example.org", Net({A: (200, body)}))
    assert ac.outside("a@example.org", s) == ("smtp.hosting.test",)


def test_a_known_provider_is_not_an_outsider():
    assert ac.outside("a@icloud.com", ac.preset("a@icloud.com")) == ()


def test_the_same_registrable_domain_is_not_outside():
    body = config(imap=server("imap", "a.b.example.org", 993))
    s = discover("a@mail.example.org", Net({"https://autoconfig.mail.example.org/mail/config-v1.1.xml": (200, body)}))
    assert ac.outside("a@mail.example.org", s) == ()


def test_two_level_suffix_counts_as_registrable():
    body = config(imap=server("imap", "imap.example.co.uk", 993), smtp=server("smtp", "smtp.other.co.uk", 465))
    s = discover("a@example.co.uk", Net({"https://autoconfig.example.co.uk/mail/config-v1.1.xml": (200, body)}))
    assert ac.outside("a@example.co.uk", s) == ("smtp.other.co.uk",)


def test_documentation_url_only_https():
    good = '<documentation url="https://docs.example.org/setup"/>'
    assert discover("a@example.org", Net({A: (200, config(extra=good))})).help_url == "https://docs.example.org/setup"
    for bad in ("http://docs.example.org/", "javascript:alert(1)", "https://user:pw@docs.example.org/",
                "https://127.0.0.1/x"):
        extra = f'<documentation url="{bad}"/>'
        assert discover("a@example.org", Net({A: (200, config(extra=extra))})).help_url == ""


# --- malformed and hostile XML -------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not xml at all",
        b"<clientConfig><emailProvider>",
        b"<other/>",
        b'<?xml version="1.0"?><!DOCTYPE clientConfig [<!ENTITY a "b">]><clientConfig/>',
        b"<!doctype clientConfig><clientConfig/>",
        b'<clientConfig><!ENTITY x "y"></clientConfig>',
        config().decode().encode("utf-16"),
        b"<clientConfig>\x00</clientConfig>",
        b"<clientConfig>" + b"<a>" * 50000 + b"</clientConfig>",
        b"<clientConfig>" + b"<x/>" * 3000 + b"</clientConfig>",
    ],
)
def test_hostile_bodies_give_none(body):
    net = Net({A: (200, body), W: (200, body), M: (200, body)})
    assert discover("a@example.org", net) is None


def test_doctype_with_valid_servers_still_refused():
    body = b'<!DOCTYPE x [<!ENTITY e "boom">]>' + config()
    assert discover("a@example.org", Net({A: (200, body)})) is None


def test_hostile_first_source_falls_through_to_next():
    net = Net({A: (200, b"<!DOCTYPE x>"), W: (200, config())})
    assert discover("a@example.org", net).source == "domain"


# --- size ----------------------------------------------------------------------------------


def test_oversized_body_refused():
    big = config(extra="<!-- " + "x" * ac.MAX_BYTES + " -->")
    assert len(big) > ac.MAX_BYTES
    assert discover("a@example.org", Net({A: (200, big), W: (200, big), M: (200, big)})) is None


def test_body_just_under_limit_accepted():
    pad = ac.MAX_BYTES - len(config(extra="<!---->")) - 10
    body = config(extra="<!--" + "x" * pad + "-->")
    assert len(body) <= ac.MAX_BYTES
    assert discover("a@example.org", Net({A: (200, body)})) is not None


def test_declared_length_too_big_refused():
    net = Net({A: (200, config(), {"content-length": str(ac.MAX_BYTES + 1)})})
    # The mock recomputes nothing: the header is what the server claims.
    assert discover("a@example.org", net) is None


def test_streamed_body_stops_at_limit():
    def chunks(request):
        async def gen():
            for _ in range(1000):
                yield b"x" * 4096

        return httpx.Response(200, content=gen())

    assert discover("a@example.org", Net({A: chunks, W: chunks, M: chunks})) is None


# --- redirects -----------------------------------------------------------------------------


def redirect(location, status=302):
    return (status, b"", {"location": location})


def test_redirect_within_domain_followed():
    net = Net({A: redirect(W), W: (200, config())})
    assert discover("a@example.org", net).source == "domain"
    assert net.urls == [A, W]


def test_redirect_to_subdomain_and_relative_followed():
    net = Net({A: redirect("https://config.example.org/x"), "https://config.example.org/x": redirect("/y"),
               "https://config.example.org/y": (200, config())})
    assert discover("a@example.org", net) is not None


def test_redirect_to_other_host_refused():
    net = Net({A: redirect("https://evil.test/c.xml"), "https://evil.test/c.xml": (200, config())})
    assert discover("a@example.org", net) is None
    assert "https://evil.test/c.xml" not in net.urls


def test_lookalike_suffix_refused():
    net = Net({A: redirect("https://notexample.org/c.xml"), "https://notexample.org/c.xml": (200, config())})
    assert discover("a@example.org", net) is None
    assert "https://notexample.org/c.xml" not in net.urls


def test_redirect_to_http_refused():
    net = Net({A: redirect("http://autoconfig.example.org/c.xml"), "http://autoconfig.example.org/c.xml": (200, config())})
    assert discover("a@example.org", net) is None
    assert "http://autoconfig.example.org/c.xml" not in net.urls


@pytest.mark.parametrize(
    "location",
    ["https://user:pw@autoconfig.example.org/x", "https://autoconfig.example.org:8443/x", "ftp://example.org/x",
     "https://127.0.0.1/x", "", "//evil.test/x"],
)
def test_other_redirect_targets_refused(location):
    net = Net({A: redirect(location)})
    assert discover("a@example.org", net) is None
    assert len(net.log) == 3 or all("evil.test" not in u for u in net.urls)
    assert not any(u.startswith(("ftp", "https://127.0.0.1")) for u in net.urls)


def test_redirect_loop_is_bounded():
    net = Net({A: redirect(A)})
    assert discover("a@example.org", net) is None
    assert net.urls.count(A) == ac._MAX_REDIRECTS + 1


def test_ispdb_redirect_cannot_leave_ispdb_host():
    net = Net({M: redirect("https://example.org/c.xml"), "https://example.org/c.xml": (200, config())})
    assert discover("a@example.org", net) is None
    assert "https://example.org/c.xml" not in net.urls


def test_client_that_follows_redirects_is_not_trusted():
    net = Net({A: redirect("https://evil.test/c.xml"), "https://evil.test/c.xml": (200, config())})

    async def go():
        async with net.client(follow_redirects=True) as client:
            return await ac.discover("a@example.org", client=client)

    assert run(go()) is None
    assert "https://evil.test/c.xml" not in net.urls


# --- private addresses ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "addresses",
    [["127.0.0.1"], ["10.1.2.3"], ["192.168.0.9"], ["172.16.5.5"], ["169.254.169.254"], ["::1"], ["fe80::1"],
     ["fd00::1"], ["0.0.0.0"], ["::ffff:127.0.0.1"], ["100.64.0.1"], ["93.184.216.34", "10.0.0.1"], ["not-an-ip"], []],
)
def test_private_resolution_refused(resolver, addresses):
    for host in ("autoconfig.example.org", "example.org", "autoconfig.thunderbird.net"):
        resolver[host] = addresses
    net = Net({A: (200, config()), W: (200, config()), M: (200, config())})
    assert discover("a@example.org", net) is None
    assert net.log == []


def test_private_redirect_hop_refused(resolver):
    resolver["internal.example.org"] = ["10.0.0.5"]
    net = Net({A: redirect("https://internal.example.org/c.xml"), "https://internal.example.org/c.xml": (200, config())})
    assert discover("a@example.org", net) is None
    assert "https://internal.example.org/c.xml" not in net.urls


def test_unresolvable_name_is_a_miss(monkeypatch):
    async def fail(host):
        raise OSError("no such name")

    monkeypatch.setattr(ac, "_resolve", fail)
    net = Net({A: (200, config())})
    assert discover("a@example.org", net) is None
    assert net.log == []


def test_public_addresses_pass(resolver):
    resolver["autoconfig.example.org"] = ["2606:4700::1111", "93.184.216.34"]
    assert discover("a@example.org", Net({A: (200, config())})) is not None


# --- time ----------------------------------------------------------------------------------


def test_slow_source_times_out_and_next_is_tried(monkeypatch):
    monkeypatch.setattr(ac, "_EACH_SECONDS", 0.05)

    async def slow(request):
        await asyncio.sleep(5)
        return httpx.Response(200, content=config())

    def handler(request):
        return slow(request) if str(request.url) == A else httpx.Response(200, content=config())

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await ac.discover("a@example.org", client=client)

    assert run(go()).source == "domain"


def test_total_time_is_bounded(monkeypatch):
    monkeypatch.setattr(ac, "_EACH_SECONDS", 0.2)
    monkeypatch.setattr(ac, "_TOTAL_SECONDS", 0.05)

    async def slow(request):
        await asyncio.sleep(5)
        return httpx.Response(200, content=config())

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
            return await ac.discover("a@example.org", client=client)

    assert run(go()) is None


# --- manual --------------------------------------------------------------------------------


def test_manual_defaults():
    s = ac.manual("Me@Example.org", "imap.example.org", 993, "smtp.example.org", "587")
    assert s.imap == ac.Server("imap.example.org", 993, "tls")
    assert s.smtp == ac.Server("smtp.example.org", 587, "starttls")
    assert s.username == "Me@example.org" and s.source == "manual" and s.sent_copy == "append"
    assert s.hint == "" and s.help_url == ""


def test_manual_options_and_ip_literals():
    s = ac.manual("a@example.org", "127.0.0.1", 143, "[::1]", 465, " user ", imap_security="starttls",
                  smtp_security="tls", sent_copy="server")
    assert s.imap == ac.Server("127.0.0.1", 143, "starttls")
    assert s.smtp == ac.Server("::1", 465, "tls")
    assert s.username == "user" and s.sent_copy == "server"


@pytest.mark.parametrize(
    "args",
    [
        ("nope", "imap.example.org", 993, "smtp.example.org", 465),
        ("a@example.org", "", 993, "smtp.example.org", 465),
        ("a@example.org", "imap.example.org", 993, None, 465),
        ("a@example.org", "imap example.org", 993, "smtp.example.org", 465),
        ("a@example.org", "imap.example.org/x", 993, "smtp.example.org", 465),
        ("a@example.org", "imap.example.org", 0, "smtp.example.org", 465),
        ("a@example.org", "imap.example.org", 70000, "smtp.example.org", 465),
        ("a@example.org", "imap.example.org", "x", "smtp.example.org", 465),
        ("a@example.org", "imap.example.org", True, "smtp.example.org", 465),
        ("a@example.org", "imap.example.org", 993, "smtp.example.org", None),
        ("a@example.org", "imap.example.org", 993, "smtp.example.org", 465, "bad\nname"),
    ],
)
def test_manual_rejects_with_plain_sentence(args):
    with pytest.raises(ValueError) as caught:
        ac.manual(*args)
    message = str(caught.value)
    assert message.endswith(".") and len(message) < 120


@pytest.mark.parametrize("mode", ["none", "plain", "ssl", "", 1])
def test_manual_refuses_unencrypted(mode):
    with pytest.raises(ValueError, match="encryption"):
        ac.manual("a@example.org", "imap.example.org", 143, "smtp.example.org", 25, imap_security=mode)
    with pytest.raises(ValueError, match="encryption"):
        ac.manual("a@example.org", "imap.example.org", 993, "smtp.example.org", 25, smtp_security=mode)


def test_manual_bad_sent_copy():
    with pytest.raises(ValueError):
        ac.manual("a@example.org", "imap.example.org", 993, "smtp.example.org", 465, sent_copy="maybe")
