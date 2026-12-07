"""Storage for preferences + live state, via the GitHub REST API.

  * preferences.json on the `bot-state` branch — edited from the control
    panel, re-read by the bot every cycle. (Falls back to the copy on the
    default branch the first time.) Kept off `main` so changing a setting
    never triggers a redeploy of the panel.
  * state.json on the `bot-state` branch — written by the bot (status, logs,
    email de-dup memory), read by the panel.

Auth: GH_TOKEN / GITHUB_TOKEN. In Actions that's the workflow token; on the
panel host it's a fine-grained PAT (Contents + Actions: read/write, this repo).

For local development set LOCAL_STATE_DIR to use plain files instead.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any, Optional

import httpx

API = "https://api.github.com"
WORKFLOW_FILE = os.getenv("WORKFLOW_FILE", "bot.yml")


class GitHubState:
    def __init__(self) -> None:
        self.repo = os.environ.get("GITHUB_REPOSITORY", "")       # "owner/name"
        self.token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
        self.state_branch = os.getenv("STATE_BRANCH", "bot-state")
        self.prefs_path = os.getenv("PREFS_PATH", "preferences.json")
        self.state_path = os.getenv("STATE_PATH", "state.json")
        self.http = httpx.AsyncClient(
            base_url=API,
            timeout=30.0,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        self._default_branch: Optional[str] = None
        self._state_sha: Optional[str] = None

    async def close(self) -> None:
        await self.http.aclose()

    async def default_branch(self) -> str:
        if self._default_branch is None:
            r = await self.http.get(f"/repos/{self.repo}")
            r.raise_for_status()
            self._default_branch = r.json().get("default_branch", "main")
        return self._default_branch

    async def ensure_state_branch(self) -> None:
        r = await self.http.get(f"/repos/{self.repo}/branches/{self.state_branch}")
        if r.status_code == 200:
            return
        base = await self.default_branch()
        ref = await self.http.get(f"/repos/{self.repo}/git/ref/heads/{base}")
        ref.raise_for_status()
        sha = ref.json()["object"]["sha"]
        await self.http.post(
            f"/repos/{self.repo}/git/refs",
            json={"ref": f"refs/heads/{self.state_branch}", "sha": sha},
        )

    async def _get_json(self, path: str, ref: str) -> tuple[dict[str, Any], Optional[str]]:
        r = await self.http.get(f"/repos/{self.repo}/contents/{path}", params={"ref": ref})
        if r.status_code != 200:
            return {}, None
        body = r.json()
        try:
            return json.loads(base64.b64decode(body["content"])), body.get("sha")
        except Exception:  # noqa: BLE001
            return {}, body.get("sha")

    async def _put_json(self, path: str, branch: str, obj: Any, message: str,
                        sha: Optional[str]) -> httpx.Response:
        content = base64.b64encode(
            json.dumps(obj, ensure_ascii=False, default=str, indent=2).encode() + b"\n"
        ).decode()
        payload: dict[str, Any] = {"message": message, "content": content, "branch": branch}
        if sha:
            payload["sha"] = sha
        return await self.http.put(f"/repos/{self.repo}/contents/{path}", json=payload)

    # ---------------------------------------------------------------- prefs
    async def read_prefs(self) -> dict[str, Any]:
        data, sha = await self._get_json(self.prefs_path, self.state_branch)
        if sha is None:  # not migrated yet: seed from the default branch
            data, _ = await self._get_json(self.prefs_path, await self.default_branch())
        return data

    async def write_prefs(self, prefs: dict[str, Any], message: str) -> None:
        branch = self.state_branch
        for _ in range(3):
            _, sha = await self._get_json(self.prefs_path, branch)
            r = await self._put_json(self.prefs_path, branch, prefs,
                                     f"{message} [skip ci]", sha)
            if r.status_code in (200, 201):
                return
            if r.status_code not in (409, 422):
                break
        r.raise_for_status()

    # ---------------------------------------------------------------- state
    async def read_state(self) -> dict[str, Any]:
        data, sha = await self._get_json(self.state_path, self.state_branch)
        if sha:
            self._state_sha = sha
        return data

    async def write_state(self, obj: dict[str, Any]) -> None:
        r = await self._put_json(self.state_path, self.state_branch, obj,
                                 "state update [skip ci]", self._state_sha)
        if r.status_code in (409, 422):
            # sha out of date — refetch and retry once
            _, self._state_sha = await self._get_json(self.state_path, self.state_branch)
            r = await self._put_json(self.state_path, self.state_branch, obj,
                                     "state update [skip ci]", self._state_sha)
        r.raise_for_status()
        self._state_sha = r.json()["content"]["sha"]

    # ------------------------------------------------------------- workflow
    async def workflow_info(self) -> dict[str, Any]:
        w = await self.http.get(f"/repos/{self.repo}/actions/workflows/{WORKFLOW_FILE}")
        runs = await self.http.get(
            f"/repos/{self.repo}/actions/workflows/{WORKFLOW_FILE}/runs",
            params={"per_page": 5},
        )
        info: dict[str, Any] = {"state": None, "runs": []}
        if w.status_code == 200:
            info["state"] = w.json().get("state")
        if runs.status_code == 200:
            info["runs"] = [
                {k: r.get(k) for k in ("status", "conclusion", "event", "created_at",
                                       "updated_at", "html_url")}
                for r in runs.json().get("workflow_runs", [])
            ]
        return info

    async def set_workflow_enabled(self, enabled: bool) -> None:
        verb = "enable" if enabled else "disable"
        r = await self.http.put(
            f"/repos/{self.repo}/actions/workflows/{WORKFLOW_FILE}/{verb}")
        r.raise_for_status()

    async def dispatch_workflow(self) -> None:
        r = await self.http.post(
            f"/repos/{self.repo}/actions/workflows/{WORKFLOW_FILE}/dispatches",
            json={"ref": await self.default_branch()},
        )
        r.raise_for_status()


class LocalState:
    """File-backed stand-in for GitHubState (local development / tests)."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.workflow_state = "active"

    def _read(self, name: str) -> dict[str, Any]:
        p = self.root / name
        return json.loads(p.read_text()) if p.exists() else {}

    def _write(self, name: str, obj: Any) -> None:
        (self.root / name).write_text(
            json.dumps(obj, ensure_ascii=False, default=str, indent=2))

    async def close(self) -> None: ...
    async def ensure_state_branch(self) -> None: ...
    async def read_prefs(self) -> dict[str, Any]: return self._read("preferences.json")
    async def write_prefs(self, prefs: dict[str, Any], message: str) -> None:
        self._write("preferences.json", prefs)
    async def read_state(self) -> dict[str, Any]: return self._read("state.json")
    async def write_state(self, obj: dict[str, Any]) -> None: self._write("state.json", obj)
    async def workflow_info(self) -> dict[str, Any]:
        return {"state": self.workflow_state, "runs": []}
    async def set_workflow_enabled(self, enabled: bool) -> None:
        self.workflow_state = "active" if enabled else "disabled_manually"
    async def dispatch_workflow(self) -> None: ...


def make_store():
    local = os.getenv("LOCAL_STATE_DIR")
    return LocalState(local) if local else GitHubState()
