"""Local Lightdash account and browser session for the lesson launcher."""

from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import time
from urllib.error import HTTPError
from urllib import request
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request

from scripts.lesson import NoRedirect, matches, private_file, save

ORIGIN = "http://127.0.0.1:8080"
ACCOUNT_FILE = "lightdash-account.json"


class LightdashAPI:
    def __init__(self):
        self.cookies = CookieJar()
        self.opener = request.build_opener(ProxyHandler({}), NoRedirect, HTTPCookieProcessor(self.cookies))

    def request(self, path, body=None, *, key=None, method=None):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "ApiKey " + key
        request = Request(f"{ORIGIN}/api/v1/{path}", headers=headers, method=method,
                          data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(request, timeout=20) as response:
                return json.load(response)["results"]
        except HTTPError as error:
            status = error.code
            error.close()
            if status in (401, 403):
                raise PermissionError(status) from None
            raise ValueError(f"Lightdash {method or request.get_method()} {path} returned HTTP {status}. Response suppressed.") from None
        except (OSError, ValueError, KeyError):
            raise ValueError(f"Lightdash {path} did not return a usable API response. Response suppressed.") from None


def require_owned_forward(state):
    try:
        forward = json.loads(private_file(state / "processes.json"))["lightdash"]
    except (FileNotFoundError, KeyError):
        forward = None
    expected = ["kubectl", "--kubeconfig", str(state / "kubeconfig"),
                "--context", "k3d-sandbox", "-n", "default", "--request-timeout=15s",
                "port-forward", "--address", "127.0.0.1", "svc/lightdash", "8080:8080"]
    if not forward or forward["argv"] != expected or not matches(forward):
        raise ValueError("Automatic Lightdash login needs the lesson-owned port forward on 8080. "
                         "Close any separately started Lightdash listener and retry make demo.")


def api_key(state):
    path = state / ACCOUNT_FILE
    try:
        key = json.loads(private_file(path)).get("api_key")
    except FileNotFoundError:
        key = None
    if key is None:
        try:
            key = private_file(state / "lightdash-api-key").decode().strip()
        except FileNotFoundError:
            return None
    if not key or any(char.isspace() for char in key):
        raise ValueError("Invalid saved Lightdash API key.")
    return key


def ensure_account(config_path, config, health):
    """Call only after validating the pinned local serving stack and release."""
    state = config_path.parent
    account_path = state / ACCOUNT_FILE
    api = LightdashAPI()
    try:
        account = json.loads(private_file(account_path))
    except FileNotFoundError:
        account = None
    if account is not None or health.get("requiresOrgRegistration") is True:
        require_owned_forward(state)
    key = api_key(state)
    if key:
        try:
            return key, api.request("org/projects", key=key)
        except PermissionError:
            pass

    if health.get("requiresOrgRegistration") is True:
        # Lightdash 0.1575 creates the first organization with its first user.
        # Save credentials before POST so a lost response can be recovered by login.
        if account is None:
            account = {"email": f"demo-{secrets.token_hex(8)}@de-for-fun.invalid",
                       "password": secrets.token_urlsafe(32)}
        account.pop("api_key", None)
        save(account_path, account)
        for field in ("project_uuid", "lightdash_sync"):
            config.pop(field, None)
        save(config_path, config)
        try:
            api.request("user", {"firstName": "Lesson", "lastName": "Demo", **account})
        except PermissionError:
            raise ValueError("Lightdash refused first-account registration.") from None
    elif account is None:
        raise ValueError("Lightdash already has an organization and no usable lesson API key. "
                         "Sign in as its owner, finish onboarding, and supply a key with make lesson-key.")

    # Explicit login also works if registration succeeded on a previous attempt
    # but setup completion or token creation did not.
    try:
        user = api.request("login", {field: account[field] for field in ("email", "password")})
        if user.get("isSetupComplete") is not True:
            api.request("user/me/complete", {
                "organizationName": "DE for Fun", "jobTitle": "",
                "enableEmailDomainAccess": False, "isMarketingOptedIn": False,
                "isTrackingAnonymized": False,
            }, method="PATCH")
        token = api.request("user/me/personal-access-tokens", {
            "description": "Local lesson launcher", "expiresAt": None, "autoGenerated": False,
        })["token"]
        projects = LightdashAPI().request("org/projects", key=token)
    except PermissionError:
        raise ValueError("Lightdash rejected the saved demo credentials or token. "
                         "Existing accounts were left in place.") from None
    account["api_key"] = token
    save(account_path, account)
    return token, projects


def open_project(url, state, open_url):
    """Hand a normal Lightdash login cookie to the browser via a one-use loopback URL."""
    try:
        account = json.loads(private_file(state / ACCOUNT_FILE))
    except FileNotFoundError:
        open_url(url)
        return
    require_owned_forward(state)
    api = LightdashAPI()
    try:
        api.request("login", {field: account[field] for field in ("email", "password")})
    except PermissionError:
        raise ValueError("Lightdash rejected the saved browser login.") from None
    cookie = next((item for item in api.cookies if item.name == "connect.sid"), None)
    if cookie is None or cookie.secure or cookie.path != "/":
        raise ValueError("Lightdash login did not issue the expected local browser cookie.")
    path = "/" + secrets.token_urlsafe(32)

    class Handoff(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path != path or self.headers.get("Host") != address:
                self.send_error(404)
                return
            self.send_response(303)
            self.send_header("Set-Cookie", f"{cookie.name}={cookie.value}; Path=/; HttpOnly; SameSite=Lax")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Location", url)
            self.end_headers()
            self.server.delivered = True

        def setup(self):
            self.request.settimeout(2)
            super().setup()

    with HTTPServer(("127.0.0.1", 0), Handoff) as server:
        address = f"127.0.0.1:{server.server_port}"
        server.delivered = False
        server.timeout = 1
        open_url(f"http://{address}{path}")
        deadline = time.monotonic() + 15
        while not server.delivered and time.monotonic() < deadline:
            server.handle_request()
        if not server.delivered:
            raise ValueError("Browser did not accept the local Lightdash login handoff.")
