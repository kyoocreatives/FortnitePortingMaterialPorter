"""Client for the app's bridge (see Bridge.cs)."""
import hashlib
import http.client
import json
import os
import threading
import time
import urllib.parse


class AppError(RuntimeError):
    pass


CONNECT_TIMEOUT = 3.0     # seconds
READ_TIMEOUT = 120.0      # a first texture may stream from Epic's CDN
PREFETCH_WORKERS = 6

_local = threading.local()     # a prefetch thread's own connection


def fetch_dir():
    """Folder for files fetched from the app, under Blender's own %LOCALAPPDATA%."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "MaterialPorter", "fetched")
    os.makedirs(d, exist_ok=True)
    return d


class AppClient:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.memo = {}
        self._found = set()     # paths seen on disk this job (a stat costs 0.25 ms; maps ask 40k times)
        u = urllib.parse.urlsplit(self.url)
        self._host, self._port = u.hostname or "localhost", u.port or 80
        self._conn = None
        self.max_texture = 0        # texture size cap in pixels (0: full size)
        # Size By Object (texture_sizes): sizes below the cap by texture, the materials they're for, whether the
        # material being built is one, and the cap each texture's image was loaded at
        self.sizes, self.sized, self.sizing, self.loaded = {}, set(), False, {}
        self.waits = {}             # route: (requests, seconds), for the import's log (progress.py)
        self._pending = {}          # (route, path): a prefetch's future
        self._pool = None
        self._down = []             # non-empty once a prefetch found the app not answering

    def close(self):
        """Stops prefetching (a new import has its own client)."""
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def _fetch(self, route, path, cap=None):
        """(status, body) of GET /route?path=..., over one kept-alive connection."""
        t0 = time.perf_counter()
        try:
            return self._request(route, path, cap)
        finally:
            n, s = self.waits.get(route, (0, 0.0))
            self.waits[route] = (n + 1, s + time.perf_counter() - t0)

    def _request(self, route, path, cap=None):
        query = {"path": path}
        cap = self.max_texture if cap is None else cap
        if route == "texture" and cap:
            query["cap"] = cap
        target = "/%s?%s" % (route, urllib.parse.urlencode(query))
        for attempt in (0, 1):
            try:
                if self._conn is None:
                    # short connect timeout so a closed app doesn't hold the import, long read timeout
                    self._conn = http.client.HTTPConnection(self._host, self._port, timeout=CONNECT_TIMEOUT)
                    self._conn.connect()
                    self._conn.sock.settimeout(READ_TIMEOUT)
                self._conn.request("GET", target)
                r = self._conn.getresponse()
                body = r.read()
                if r.getheader("Connection", "").lower() == "close":
                    self._conn.close()
                    self._conn = None
                return r.status, body
            except (http.client.HTTPException, OSError):
                # idle connection closed by the app: retry once on a new one
                if self._conn is not None:
                    self._conn.close()
                self._conn = None
                if attempt:
                    raise

    def prefetch(self, route, paths):
        """Asks for these answers in the background, a few at a time (each on its own connection); get() waits for
        one still on its way. A map's first import spent most of its time asking for materials one by one."""
        paths = [p for p in dict.fromkeys(paths) if p and (route, p) not in self.memo and (route, p) not in self._pending]
        if not paths:
            return
        if self._pool is None:
            import concurrent.futures
            self._pool = concurrent.futures.ThreadPoolExecutor(PREFETCH_WORKERS, thread_name_prefix="mp-prefetch")
        url, down = self.url, self._down

        def one(path):
            if down:
                return None
            client = getattr(_local, "client", None)
            if client is None or client.url != url:
                client = _local.client = AppClient(url)
            try:
                return client._request(route, path)
            except (http.client.HTTPException, OSError):
                down.append(True)       # the app isn't answering: the rest aren't asked
                return None      # get() asks again and reports it

        for p in paths:
            self._pending[(route, p)] = self._pool.submit(one, p)

    def get(self, route, path, cap=None):
        key = (route, path) if cap is None else (route, path, cap)
        pending = self._pending.pop(key, None)
        if pending is not None and key not in self.memo:
            t0 = time.perf_counter()
            answer = pending.result()
            n, s = self.waits.get(route, (0, 0.0))
            self.waits[route] = (n + 1, s + time.perf_counter() - t0)
            if answer is not None:
                self._store(key, route, path, *answer)
        if key not in self.memo:
            try:
                status, body = self._fetch(route, path, cap)
            except OSError as e:
                raise AppError("the Material Porter app isn't answering at %s (%s)" % (self.url, e))
            except http.client.HTTPException as e:
                raise AppError("the Material Porter app's answer broke off (%s)" % e)
            self._store(key, route, path, status, body)
        v = self.memo[key]
        if isinstance(v, AppError):
            raise v
        return v

    def _store(self, key, route, path, status, body):
        if status == 200:
            self.memo[key] = json.loads(body.decode("utf-8"))
        else:
            try:
                msg = json.loads(body.decode("utf-8")).get("error", str(status))
            except Exception:
                msg = "HTTP %d" % status
            self.memo[key] = AppError("%s %s: %s" % (route, path, msg))

    def local(self, path):
        """Path Blender can open for a file the app exported: the app's path, else a copy fetched over the bridge."""
        if not path or path in self._found:
            return path
        if os.path.exists(path):
            self._found.add(path)
            return path
        key = ("file", path)
        if key not in self.memo:
            # short name: the app's names run long and Blender's Python can't open paths past 260 characters
            base = os.path.basename(path.replace("\\", "/"))
            stem, ext = os.path.splitext(base)
            digest = hashlib.sha1(path.lower().encode("utf-8")).hexdigest()[:12]
            dest = os.path.join(fetch_dir(), "%s_%s%s" % (digest, stem.split("~")[-1][:48], ext))
            # refetched each job: the app may have written a better copy since (full mips streamed in)
            try:
                status, data = self._fetch("file", path)
            except (http.client.HTTPException, OSError) as e:
                raise AppError("Blender can't open %s and the app didn't hand it over (%s)" % (path, e))
            if status != 200:
                raise AppError("Blender can't open %s and the app didn't hand it over (HTTP %d)" % (path, status))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            self.memo[key] = dest
        return self.memo[key]

    def graph(self, path):
        """A material or function graph's dump, as a local file."""
        return self.local(self.get("graph", path)["file"])

    def wanted(self, path):
        """The size cap this import wants a texture at (0: full size)."""
        from .texture_sizes import norm
        size = self.sizes.get(norm(path)) if self.sizing else None
        return min(self.max_texture, size) if size and self.max_texture else self.max_texture

    def texture(self, path):
        """{"File", "Srgb", "Kind", "Width", "Height", "Depth", "Hdr", "Cap"}, File local. A texture already loaded larger
        is asked for at that size (one image per texture)."""
        from .texture_sizes import larger, norm
        cap, have = self.wanted(path), self.loaded.get(norm(path))
        if have is not None and larger(have, cap):
            cap = have
        rec = dict(self.get("texture", path, cap))
        rec["File"] = self.local(rec["File"])
        rec["Cap"] = cap
        return rec

    def collection(self, path):
        """{"scalars": {...}, "vectors": {...}}"""
        return self.get("collection", path)
