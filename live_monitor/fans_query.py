"""On-demand guest profile cards, restricted to explicitly selected anchors.

No saved login, browser, live connection, database write or automatic polling.
Endpoint references and limits: docs/fans-query.md.
"""

# Lookup people and results are never persisted. The independent reference
# configuration managed by FansQueries below is the sole database write.

import re
import secrets
import threading
import time
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import requests

from .fans_entitlements import profile_entitlements
from .sources import (
    USER_AGENT,
    first_image,
    room_from_enter,
    room_from_html,
    signed_params,
)


class FansQueryError(Exception):
    def __init__(self, code, message, status=502):
        super().__init__(message)
        self.code, self.status = code, status


REFERENCE_ROOM_URL = re.compile(r'https://live\.douyin\.com/[1-9][0-9]{4,19}')


def numeric_id(value):
    text = str(value) if type(value) in (str, int) else ""
    return text if re.fullmatch(r"[1-9]\d{4,23}", text) and text != "111111" else ""


def secure_id(value):
    return (
        value
        if isinstance(value, str)
        and re.fullmatch(r"MS4wLjAB[A-Za-z0-9_-]{8,180}", value)
        else ""
    )


HOSTS = {
    "live.douyin.com",
    "www.douyin.com",
    "douyin.com",
    "v.douyin.com",
    "www.iesdouyin.com",
    "iesdouyin.com",
    "webcast.amemv.com",
}


def allowed_url(value):
    try:
        p = urlsplit(value)
        return (
            p.scheme == "https"
            and p.hostname in HOSTS
            and not p.username
            and not p.password
            and p.port in (None, 443)
        )
    except (ValueError, TypeError):
        return False


class GuestSession(requests.Session):
    def __init__(self):
        super().__init__()
        self.trust_env = False
        self.headers.update(
            {"User-Agent": USER_AGENT, "Referer": "https://live.douyin.com/"}
        )

    def send(self, request, **kwargs):
        if not allowed_url(request.url):
            raise FansQueryError("unsafe_url", "查询只接受抖音 HTTPS 链接", 400)
        return super().send(request, **kwargs)


def person(raw):
    if not isinstance(raw, dict) or raw.get("is_anonymous"):
        return None
    uid = numeric_id(raw.get("id_str") or raw.get("uid") or raw.get("id"))
    sec = secure_id(raw.get("sec_uid") or raw.get("sec_user_id"))
    if not uid and not sec:
        return None
    return {
        "uid": uid,
        "sec_uid": sec,
        "nickname": str(raw.get("nickname") or "")[:100],
        "display_id": str(
            raw.get("display_id") or raw.get("unique_id") or raw.get("short_id") or ""
        )[:50],
        "avatar": first_image(raw.get("avatar_thumb")),
    }


def same_person(expected, actual):
    if not actual:
        return False
    matched = False
    for key in ("uid", "sec_uid"):
        if expected.get(key) and actual.get(key):
            if expected[key] != actual[key]:
                return False
            matched = True
    return matched


def integer(value, maximum=1000):
    return value if type(value) is int and 0 <= value <= maximum else None


def card_result(body, expected, anchor):
    """Both target and badge owner must match; absence is never nonmembership."""
    if (
        not isinstance(body, dict)
        or type(body.get("status_code")) is not int
        or body["status_code"] != 0
    ):
        raise FansQueryError("platform_unavailable", "平台暂未返回可核对的资料")
    data = body.get("data")
    data = data if isinstance(data, dict) else {}
    profile = data.get("user_profile")
    profile = profile if isinstance(profile, dict) else {}
    candidates = [profile.get("base_info"), data.get("user_data"), data.get("user")]
    identities = [person(v) for v in candidates if person(v)]
    if not identities or any(not same_person(expected, p) for p in identities):
        raise FansQueryError(
            "target_mismatch", "返回用户与查询对象不一致，已忽略资料", 409
        )
    actual = next((p for p in identities if p["uid"]), identities[0])
    if not numeric_id(actual["uid"]):
        raise FansQueryError("target_unverified", "尚未核实目标用户编号")
    fans = profile.get("fans_club")
    if not isinstance(fans, dict):
        user = data.get("user_data")
        fans = user.get("fans_club") if isinstance(user, dict) else None
    club = fans.get("data") if isinstance(fans, dict) else None
    club = club if isinstance(club, dict) else {}
    owner = numeric_id(club.get("anchor_id"))
    level = integer(club.get("level"))
    found = owner == anchor["anchor_id"] and level is not None and level > 0
    entitlements = profile_entitlements(
        profile, data.get("user_data"), anchor["anchor_id"], level if found else None,
        same_person(expected, person(profile.get("base_info"))),
        same_person(expected, person(data.get("user_data"))),
    )
    return {
        "anchor_id": anchor["anchor_id"],
        "anchor_name": anchor["nickname"],
        "anchor_avatar": anchor.get("avatar") or "",
        "state": "found" if found else "unknown",
        "reason_code": None if found else "badge_not_returned",
        "message": "已返回此主播的灯牌资料"
        if found
        else "未返回可核实的此主播灯牌，不能据此判定未加入",
        "badge_name": str(club.get("club_name") or "")[:100] if found else None,
        "level": level if found else None,
        "platform_fan_status": integer(club.get("user_fans_club_status"))
        if found
        else None,
        **entitlements,
        # No period, current paid guardian status or money inferred from level.
        "membership_period": None,
        "contribution": None,
    }


class FansClient:
    MAX_REQUESTS = 16
    MAX_BYTES = 3 * 1024 * 1024

    def __init__(self, cancelled=lambda: False, session=None):
        self.session = session or GuestSession()
        self.cancelled = cancelled
        self.deadline = time.monotonic() + 50
        self.requests = 0
        self.last_request = float("-inf")
        self.trace = []
        self.guest_ready = False
        self.verified_target = None

    def close(self):
        self.session.close()
        self.verified_target = None

    def bootstrap(self):
        if self.guest_ready:
            return
        location, _ = self.get('https://live.douyin.com/')
        if location:
            raise FansQueryError('guest_unavailable', '游客环境暂不可用，请稍后再查')
        self.guest_ready = True

    def check(self):
        if self.cancelled():
            raise FansQueryError("cancelled", "查询已取消", 409)
        if time.monotonic() >= self.deadline:
            raise FansQueryError(
                "query_limit", "查询达到时间或请求上限，请缩小范围", 504
            )

    def get(self, url, params=None, sign=True):
        self.check()
        if self.requests >= self.MAX_REQUESTS:
            raise FansQueryError("query_limit", "查询达到请求上限，请缩小范围", 504)
        if not allowed_url(url):
            raise FansQueryError("unsafe_url", "查询链接不受支持", 400)
        while time.monotonic() - self.last_request < 0.5:
            self.check()
            time.sleep(0.05)
        self.check()
        if params is not None and sign:
            params = signed_params(params, USER_AGENT)
        self.check()
        self.requests += 1
        self.last_request = time.monotonic()
        trace = {"step": urlsplit(url).path, "http_status": None}
        self.trace.append(trace)
        try:
            with self.session.get(
                url,
                params=params,
                stream=True,
                allow_redirects=False,
                timeout=(4, min(8, max(1, self.deadline - time.monotonic()))),
            ) as response:
                trace["http_status"] = response.status_code
                if response.status_code in {401, 403, 429}:
                    raise FansQueryError(
                        "platform_restricted",
                        "平台限制本次查询，请稍后重试",
                        response.status_code,
                    )
                if response.is_redirect:
                    location = urljoin(url, response.headers.get("Location", ""))
                    if not allowed_url(location):
                        raise FansQueryError(
                            "unsafe_redirect", "分享链接跳转到不支持的网站", 400
                        )
                    return location, ""
                if response.status_code != 200:
                    raise FansQueryError("http_unavailable", "资料接口暂不可用")
                chunks, size = [], 0
                for chunk in response.iter_content(65536):
                    self.check()
                    size += len(chunk)
                    if size > self.MAX_BYTES:
                        raise FansQueryError("response_limit", "资料超过查询大小限制")
                    chunks.append(chunk)
                content = b"".join(chunks).decode("utf-8", "replace")
                trace["body_bytes"] = size
                if "验证码中间页" in content:
                    raise FansQueryError(
                        "verification_required", "平台要求验证，本次查询未确认", 403
                    )
                return None, content
        except requests.RequestException:
            raise FansQueryError(
                "network_unavailable", "网络暂不可用，请稍后重试"
            ) from None

    def json(self, url, params=None, sign=True):
        import json

        location, text = self.get(url, params, sign)
        if location:
            raise FansQueryError("api_redirect", "资料接口发生跳转，本次未确认")
        try:
            body = json.loads(text)
            if not isinstance(body, dict):
                raise ValueError()
        except ValueError:
            raise FansQueryError("invalid_response", "平台未返回有效资料") from None
        code = body.get("status_code")
        self.trace[-1]["platform_status_code"] = code if type(code) is int else None
        if type(code) is not int or code != 0:
            raise FansQueryError("platform_unavailable", "平台暂未返回可核对的资料")
        return body

    def resolve_person(self, text):
        text = text.strip()
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,30}", text):
            body = self.json(
                "https://www.douyin.com/web/api/v2/user/info/",
                {"unique_id": text},
                sign=False,
            )
            raw = body.get("user_info")
            actual = person(raw)
            identifiers = (
                [str(raw.get(k) or "") for k in ("unique_id", "short_id", "display_id")]
                if isinstance(raw, dict)
                else []
            )
            if not actual or text.casefold() not in [
                x.casefold() for x in identifiers if x
            ]:
                raise FansQueryError(
                    "handle_unresolved",
                    "抖音号未能精确识别，请改用个人主页分享链接",
                    400,
                )
            return actual
        match = re.search(r'https://[^\s<>\[\]"，。]+', text)
        url = match[0].rstrip("),。；;）】!") if match else ""
        for _ in range(5):
            if not allowed_url(url):
                raise FansQueryError(
                    "invalid_profile", "请输入抖音个人主页分享链接或抖音号", 400
                )
            p = urlsplit(url)
            found = re.fullmatch(r"/(?:share/)?user/([^/]+)/?", unquote(p.path))
            query = parse_qs(p.query)
            sec = secure_id(query.get("sec_uid", query.get("sec_user_id", [""]))[0])
            uid = ""
            if found:
                sec = sec or secure_id(found[1])
                uid = numeric_id(found[1])
            if sec or uid:
                return {"uid": uid, "sec_uid": sec}
            if p.hostname != "v.douyin.com":
                break
            location, _ = self.get(url)
            if not location:
                break
            url = location
        raise FansQueryError(
            "invalid_profile", "分享内容不是可识别的个人主页，请重新复制主页链接", 400
        )

    @staticmethod
    def params(target, anchor=None):
        return {
            "aid": "6383",
            "app_name": "douyin_web",
            "live_id": "1",
            "device_platform": "web",
            "language": "zh",
            "target_uid": target.get("uid") or "0",
            "sec_target_uid": target.get("sec_uid") or "",
            "anchor_id": anchor["anchor_id"] if anchor else "0",
            "sec_anchor_id": "",
            "room_id": "0",
            "current_room_id": "0",
            "packed_level": "2",
            "with_host_info": "1",
            "source": "0",
            "request_from": "",
            "target_display_role": "0",
        }

    def identity(self, expected):
        body = self.json("https://live.douyin.com/webcast/user/", self.params(expected))
        data = body.get("data")
        actual = person(data)
        if not same_person(expected, actual) or not numeric_id(actual["uid"]):
            raise FansQueryError(
                "target_mismatch", "返回用户身份不匹配，查询已停止", 409
            )
        grade = data.get("pay_grade")
        actual["wealth_level"] = (
            integer(grade.get("level")) if isinstance(grade, dict) else None
        )
        return actual

    def resolve_anchor(self, text):
        match = re.search(
            r"https://live\.douyin\.com/([1-9]\d{4,23})/?(?:\s|$|[?])", text.strip()
        )
        if match:
            rid = match[1]
            params = {
                "aid": "6383",
                "app_name": "douyin_web",
                "live_id": "1",
                "device_platform": "web",
                "web_rid": rid,
            }
            try:
                body = self.json(
                    "https://live.douyin.com/webcast/room/web/enter/", params
                )
                room = room_from_enter(body, rid)
            except FansQueryError as error:
                if error.code in {
                    "platform_restricted",
                    "verification_required",
                    "cancelled",
                    "query_limit",
                }:
                    raise
                _, html = self.get("https://live.douyin.com/" + rid)
                try:
                    room = room_from_html(html)
                except ValueError:
                    raise FansQueryError(
                        "anchor_unresolved",
                        "暂时无法识别此主播，请选择已有主播或使用主播主页链接",
                        400,
                    ) from None
            except ValueError:
                _, html = self.get("https://live.douyin.com/" + rid)
                try:
                    room = room_from_html(html)
                except ValueError:
                    raise FansQueryError(
                        "anchor_unresolved",
                        "直播链接暂时无法识别，请选择已有主播或使用主播主页链接",
                        400,
                    ) from None
            return {
                "anchor_id": room["anchor_id"],
                "nickname": room["nickname"],
                "avatar": room.get("avatar") or "",
                "url": room.get("url") or "",
            }
        actual = self.identity(self.resolve_person(text))
        return {
            "anchor_id": actual["uid"],
            "nickname": actual["nickname"],
            "avatar": actual.get("avatar") or "",
        }

    def query(self, text, anchors, anchor_text="", *, continuation=False):
        if not text.strip() or not anchors and not anchor_text.strip():
            raise FansQueryError("anchor_required", "请输入目标用户及参照主播", 400)
        if len(anchors) + bool(anchor_text.strip()) > 5:
            raise FansQueryError("anchor_limit", "每次最多查询5位主播", 400)
        # The same explicitly continued query reuses its verified identity and
        # anonymous jar. Each batch keeps the original budget and pacing.
        self.deadline = time.monotonic() + 50
        self.requests = 0
        self.trace = []
        self.bootstrap()
        if continuation:
            target = self.verified_target
            if not target or text.strip() != self.target_url(target):
                raise FansQueryError('target_mismatch', '查询对象身份发生变化，已停止', 409)
        else:
            target = self.identity(self.resolve_person(text))
            self.verified_target = target
        anchors = list(anchors)
        if anchor_text.strip():
            anchors.append(self.resolve_anchor(anchor_text))
        unique = {a["anchor_id"]: a for a in anchors if numeric_id(a.get("anchor_id"))}
        if not 1 <= len(unique) <= 5:
            raise FansQueryError(
                "anchor_required", "请选择或输入1至5位可核实身份的参照主播", 400
            )
        rows = []
        stopped = None
        for anchor in unique.values():
            try:
                body = self.json(
                    "https://live.douyin.com/webcast/user/profile/",
                    self.params(target, anchor),
                )
                rows.append(card_result(body, target, anchor))
            except FansQueryError as error:
                if error.code in {
                    "platform_restricted",
                    "verification_required",
                    "cancelled",
                    "query_limit",
                    "target_mismatch",
                    "target_unverified",
                    "platform_unavailable",
                }:
                    # Earlier cards already passed both identity/owner checks.
                    # Return them with an explicit terminal status; never retry
                    # a restriction through a fresh context or a later batch.
                    stopped = {'code': error.code, 'message': str(error), 'status': error.status,
                               'anchor_id': anchor['anchor_id']}
                    break
                rows.append(
                    {
                        "anchor_id": anchor["anchor_id"],
                        "anchor_name": anchor["nickname"],
                        "anchor_avatar": anchor.get("avatar") or "",
                        "state": "unknown",
                        "level": None,
                        "badge_name": None,
                        "reason_code": error.code,
                        "message": str(error),
                        "membership": None,
                        "star_guard": None,
                        "contribution": None,
                    }
                )
        if not stopped:
            self.check()
        return {
            "person": target,
            "results": rows,
            "coverage": "selected_anchors",
            "used_login_session": False,
            "checked_at": time.time(),
            "request_count": self.requests,
            "source": "douyin_guest_profile",
            "notice": "只核查本次所选主播；未返回不代表未加入。会员周期、星守护和贡献未获可靠资料时保持未知。",
            'stopped': stopped,
        }

    @staticmethod
    def target_url(target):
        return ('https://www.douyin.com/user/' + target['sec_uid'] if target.get('sec_uid')
                else 'https://www.iesdouyin.com/share/user/' + target['uid'])


class FansQueries:
    def __init__(self, database):
        self.database = database
        self.lock = threading.Lock()
        self.references_lock = threading.RLock()
        self.closed = threading.Event()
        self.last_started = float("-inf")
        self.context = None
        self.context_idle_seconds = 70

    def close(self):
        self.closed.set()
        context = self.context
        if context:
            self.cancel_context(context['token'])

    def clear_context(self):
        """Caller owns the global job lock; the session has no active request."""
        with self.references_lock:
            context, self.context = self.context, None
        if context:
            context['cancelled'].set()
            context['client'].close()

    def expire_context(self):
        context = self.context
        if context and (context['cancelled'].is_set() or time.monotonic() - context['last_used'] > self.context_idle_seconds):
            self.clear_context()

    def maintenance(self):
        if self.context and self.lock.acquire(blocking=False):
            try:
                self.expire_context()
            finally:
                self.lock.release()

    def cancel_context(self, token):
        with self.references_lock:
            context = self.context
            if not context or not secrets.compare_digest(context['token'], token):
                return {'cancelled': False}
            context['cancelled'].set()
        # An in-flight worker observes the flag and closes its own client.
        if self.lock.acquire(blocking=False):
            try:
                if self.context is context:
                    self.clear_context()
            finally:
                self.lock.release()
        return {'cancelled': True}

    def references(self, *, with_urls=False):
        """Independent, persistent query references; never enroll collectors."""
        with self.references_lock:
            rows = self.database.setting('fans_query_anchors', [])
            if not isinstance(rows, list) or any(
                not isinstance(r, dict) or not numeric_id(r.get('anchor_id'))
                or not isinstance(r.get('nickname'), str)
                or not isinstance(r.get('avatar', ''), str) for r in rows
            ):
                raise FansQueryError('references_invalid', '查询主播列表无法读取，请从备份恢复数据', 409)
            references = [{k: r.get(k, '') for k in ('anchor_id', 'nickname', 'avatar')} for r in rows]
            if with_urls:
                for saved, reference in zip(rows, references):
                    url = saved.get('url')
                    if isinstance(url, str) and REFERENCE_ROOM_URL.fullmatch(url):
                        reference['url'] = url
            return references

    def save_reference(self, anchor, cancelled=lambda: False):
        if self.closed.is_set() or cancelled():
            raise FansQueryError('cancelled', '查询已取消', 409)
        if not numeric_id(anchor.get('anchor_id')) or not isinstance(anchor.get('nickname'), str) or not anchor['nickname']:
            raise FansQueryError('anchor_unresolved', '未取得可核实的主播身份', 400)
        url = anchor.get('url')
        if not isinstance(url, str) or not REFERENCE_ROOM_URL.fullmatch(url):
            url = None
        anchor = {k: anchor.get(k, '') for k in ('anchor_id', 'nickname', 'avatar')}
        with self.references_lock:
            rows = self.references(with_urls=True)
            existing = next((r for r in rows if r['anchor_id'] == anchor['anchor_id']), None)
            if existing:
                if url and existing.get('url') != url:
                    existing['url'] = url
                    self.database.set_setting('fans_query_anchors', rows)
                items = self.references()
                return {'anchor': next(r for r in items if r['anchor_id'] == anchor['anchor_id']),
                        'already_added': True, 'items': items}
            saved = {**anchor, 'url': url} if url else anchor
            rows.append(saved)
            self.database.set_setting('fans_query_anchors', rows)
            return {'anchor': anchor, 'already_added': False, 'items': self.references()}

    def add_monitor_reference(self, identifier, cancelled=lambda: False):
        row = next((r for r in self.database.streamers() if r['id'] == identifier), None)
        if not row:
            raise FansQueryError('anchor_changed', '主播已移出，请刷新后重试', 409)
        if numeric_id(row.get('anchor_id')) and row.get('nickname'):
            return self.save_reference(row, cancelled)
        return self.add_reference(row['url'], cancelled)

    def add_board_reference(self, row, cancelled=lambda: False):
        # Only the API supplies a row selected from the server's own board.
        if numeric_id(row.get('anchor_id')) and row.get('nickname'):
            return self.save_reference(row, cancelled)
        if row.get('url'):
            return self.add_reference(row['url'], cancelled)
        raise FansQueryError('anchor_unresolved', '榜单未提供可核验身份，请使用主播主页添加', 400)

    def add_reference(self, text, cancelled=lambda: False):
        if not self.lock.acquire(blocking=False):
            raise FansQueryError('query_busy', '已有查询正在处理，请稍候', 409)
        client = FansClient(lambda: self.closed.is_set() or cancelled())
        try:
            self.expire_context()
            if self.context:
                raise FansQueryError('query_busy', '已有查询正在处理，请先取消', 409)
            location, _ = client.get('https://live.douyin.com/')
            if location:
                raise FansQueryError('guest_unavailable', '游客环境暂不可用，请稍后再试')
            anchor = client.resolve_anchor(text.strip())
            if not numeric_id(anchor.get('anchor_id')):
                raise FansQueryError('anchor_unresolved', '未取得可核实的主播身份', 400)
            client.check()
            return self.save_reference(anchor, cancelled)
        finally:
            client.close()
            self.lock.release()

    def remove_reference(self, identifier):
        with self.references_lock:
            rows = [r for r in self.references(with_urls=True) if r['anchor_id'] != identifier]
            self.database.set_setting('fans_query_anchors', rows)
            return {'items': self.references()}

    def query(self, text, ids, anchor_text="", cancelled=lambda: False, reference_ids=None,
              query_token=None, keep_context=False, start_context=False):
        references = reference_ids or []
        if not ids and not references and not anchor_text.strip():
            raise FansQueryError("anchor_required", "请先选择或输入参照主播", 400)
        if (len(ids) != len(set(ids)) or len(references) != len(set(references))
                or len(ids) + len(references) + bool(anchor_text.strip()) > 5):
            raise FansQueryError("anchor_limit", "每次最多查询5位主播", 400)
        if not self.lock.acquire(blocking=False):
            raise FansQueryError("query_busy", "已有查询正在处理，请稍候", 409)
        try:
            self.expire_context()
            context = self.context
            if start_context:
                if not query_token:
                    raise FansQueryError('query_expired', '查询标识缺失，请重新查询', 400)
                if context:
                    raise FansQueryError('query_busy', '已有查询正在处理，请先取消', 409)
            elif query_token:
                if not context or not secrets.compare_digest(context['token'], query_token):
                    raise FansQueryError('query_expired', '本次查询已结束或过期，请重新查询', 409)
            elif context:
                raise FansQueryError('query_busy', '已有查询正在处理，请先取消', 409)
            if time.monotonic() - self.last_started < 10:
                raise FansQueryError("query_cooldown", "请间隔10秒再查询", 429)
            rows = {r["id"]: r for r in self.database.streamers()}
            if any(
                i not in rows or not numeric_id(rows[i].get("anchor_id")) for i in ids
            ):
                raise FansQueryError(
                    "anchor_changed", "主播资料已变化或身份尚未确认，请重新选择", 400
                )
            saved = {r['anchor_id']: r for r in self.references()} if references else {}
            if any(i not in saved for i in references):
                raise FansQueryError('anchor_changed', '查询主播已移除，请重新选择', 400)
            self.last_started = time.monotonic()
            cancellation = context['cancelled'] if context else threading.Event()
            check_cancelled = lambda: self.closed.is_set() or cancelled() or cancellation.is_set()
            client = context['client'] if context else FansClient(check_cancelled)
            client.cancelled = check_cancelled
            continuation = context is not None
            if context is None:
                # Reserve the known cancellation token before the first HTTP
                # request, including single-batch queries whose reply is lost.
                context = {'client': client, 'token': query_token or secrets.token_hex(24),
                           'cancelled': cancellation, 'last_used': time.monotonic()}
                with self.references_lock:
                    self.context = context
            retained = False
            try:
                arguments = (text,
                    [
                        {
                            "anchor_id": rows[i]["anchor_id"],
                            "nickname": rows[i]["nickname"],
                            "avatar": rows[i].get("avatar") or "",
                        }
                        for i in ids
                    ] + [saved[i] for i in references],
                    anchor_text)
                result = client.query(*arguments, continuation=True) if continuation else client.query(*arguments)
                if keep_context and not result.get('stopped'):
                    client.check()
                    context['last_used'] = time.monotonic()
                    result['query_token'] = context['token']
                    retained = True
                return result
            finally:
                if not retained:
                    self.clear_context()
        finally:
            self.lock.release()
