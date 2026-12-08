"""Send a health auto-close alert (or an explicit test) to one configured Slack DM."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


HOST = "https://slack.com/api/"
DIAGNOSTIC = re.compile(r"step=[a-z_]{1,24} http=(?:none|[1-5][0-9]{2}) reason=[a-z_]{1,32}")
SLACK_REASONS = frozenset({
    "account_inactive", "channel_not_found", "invalid_auth", "missing_scope",
    "not_allowed_token_type", "not_authed", "ratelimited", "token_revoked",
    "user_disabled", "user_not_found",
})


class AlertFailure(Exception):
    def __init__(self, step, reason, status="none"):
        self.step, self.reason, self.status = step, reason, status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # The bot token must never follow a redirect.
        return None


def config_value(dir_fd, name, pattern):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 1024):
            raise ValueError
        value = stream.read(1025).decode("ascii").removesuffix("\n")
    if not re.fullmatch(pattern, value):
        raise ValueError
    return value


def credentials(directory):
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError
            member = config_value(fd, "member-id", r"[UW][A-Z0-9]{1,40}")
            token = config_value(fd, "bot-token", r"xoxb-[A-Za-z0-9-]{12,512}")
            return member, token
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        raise AlertFailure("settings", "invalid_settings") from exc


def slack(opener, method, payload, token):
    request = Request(HOST + method, data=json.dumps(payload).encode("utf-8"), headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8",
    }, method="POST")
    try:
        with opener.open(request, timeout=3) as response:
            status = response.status
            raw = response.read(65537)
    except HTTPError as exc:
        exc.close()
        raise AlertFailure(method, "unexpected_http", exc.code) from exc
    except OSError as exc:
        raise AlertFailure(method, "request_transport") from exc
    try:
        result = json.loads(raw) if len(raw) <= 65536 else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        raise AlertFailure(method, "response_format", status)
    if result.get("ok") is not True:
        reason = result.get("error")
        if not isinstance(reason, str) or reason not in SLACK_REASONS:
            reason = "slack_rejected"
        raise AlertFailure(method, reason, status)
    return result


def send(directory, event, diagnostic=None):
    member, token = credentials(directory)
    opener = build_opener(ProxyHandler({}), NoRedirect())
    opened = slack(opener, "conversations.open", {"users": member, "return_im": True}, token)
    info = opened.get("channel")
    channel = info.get("id") if isinstance(info, dict) else None
    if not isinstance(channel, str) or not re.fullmatch(r"D[A-Z0-9]{1,40}", channel):
        raise AlertFailure("conversations.open", "invalid_channel", 200)
    if event == "test":
        text = "[TEST] Epigenome Lens production BYOK health alert is connected. No setting was changed."
    else:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        text = ("Epigenome Lens production: 라이브 조회(BYOK)가 헬스체크 두 번 실패로 자동 중지됐습니다. "
                f"캐시 설정은 변경하지 않았습니다.\n시간: {stamp}\n마지막 점검: {diagnostic}")
    slack(opener, "chat.postMessage", {"channel": channel, "text": text, "unfurl_links": False, "unfurl_media": False}, token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", choices=("test", "auto-close"))
    parser.add_argument("diagnostic", nargs="?")
    args = parser.parse_args()
    if ((args.event == "test" and args.diagnostic is not None) or
            (args.event == "auto-close" and not DIAGNOSTIC.fullmatch(args.diagnostic or ""))):
        print("BYOK Slack alert: invalid diagnostic", file=sys.stderr)
        return 2
    state = Path(os.environ.get("EPIGENOME_LENS_BYOK_STATE", Path.home() / ".local/state/epigenome-lens/byok"))
    try:
        send(state / "slack-alerts", args.event, args.diagnostic)
    except AlertFailure as exc:
        print(f"BYOK Slack alert failed: step={exc.step} http={exc.status} reason={exc.reason}", file=sys.stderr)
        return 1
    except Exception:
        # Do not print exceptions, request headers, Slack responses or recipient details.
        print("BYOK Slack alert failed: reason=internal_error", file=sys.stderr)
        return 1
    print(f"BYOK Slack alert delivered: event={args.event}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
