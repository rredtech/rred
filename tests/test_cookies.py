import json

from rred.fetchers.cookies import load_cookies


def test_netscape_format(tmp_path):
    p = tmp_path / "cookies.txt"
    p.write_text(
        "# Netscape HTTP Cookie File\n"
        ".reddit.com\tTRUE\t/\tTRUE\t1999999999\treddit_session\tabc\n"
        "#HttpOnly_.reddit.com\tTRUE\t/\tTRUE\t0\ttoken_v2\txyz\n"
        ".example.com\tTRUE\t/\tFALSE\t0\tother\t1\n"
    )
    cookies = load_cookies(p)
    assert [c["name"] for c in cookies] == ["reddit_session", "token_v2"]
    assert cookies[0]["expires"] == 1999999999
    assert cookies[1]["httpOnly"] is True and "expires" not in cookies[1]


def test_json_cookie_editor_format(tmp_path):
    p = tmp_path / "cookies.json"
    p.write_text(json.dumps([
        {"name": "reddit_session", "value": "abc", "domain": ".reddit.com", "path": "/",
         "expirationDate": 1999999999.5, "sameSite": "no_restriction", "secure": True, "httpOnly": True},
    ]))
    (c,) = load_cookies(p)
    assert c["sameSite"] == "None" and c["expires"] == 1999999999.5
