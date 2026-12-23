"""GitHub App and REST API client for repository, branch, commit, and Pull Request operations."""
from __future__ import annotations

import base64
import io
import posixpath
import stat
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple

import httpx
import jwt
from packages.config.settings import get_settings
from packages.shared.errors import GitHubIntegrationError
from packages.shared.logging import get_logger

logger = get_logger("aegiscode.github.client")


def decode_private_key(raw_key: Optional[str]) -> Optional[str]:
    """Decode PEM private key from raw multiline, escaped \\n, or base64 formats."""
    if not raw_key:
        return None
    val = raw_key.strip()
    if "BEGIN" in val and "PRIVATE KEY" in val:
        return val.replace("\\n", "\n")
    try:
        decoded = base64.b64decode(val).decode("utf-8")
        if "BEGIN" in decoded and "PRIVATE KEY" in decoded:
            return decoded
    except Exception:
        pass
    return val.replace("\\n", "\n")


class GitHubAppClient:
    """Unified GitHub App + PAT REST client with complete pagination and verification."""

    def __init__(
        self,
        app_id: Optional[str] = None,
        private_key: Optional[str] = None,
        base_url: str = "https://api.github.com",
    ):
        settings = get_settings()
        self.app_id = app_id if app_id is not None else settings.GITHUB_APP_ID
        raw_pk = private_key if private_key is not None else settings.GITHUB_PRIVATE_KEY
        self.private_key = decode_private_key(raw_pk)
        self.base_url = base_url.rstrip("/")

    @property
    def is_configured(self) -> bool:
        return bool(self.app_id and self.private_key)

    def _headers(self, token: str, bearer: bool = True) -> Dict[str, str]:
        scheme = "Bearer" if bearer else "token"
        return {
            "Authorization": f"{scheme} {token}",
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": "AegisCode-AI-Engineer/1.0",
        }

    def generate_app_jwt(self) -> str:
        """Generate RS256 JWT for GitHub App authentication."""
        if not self.is_configured:
            raise GitHubIntegrationError(
                "GitHub App credentials (GITHUB_APP_ID / GITHUB_PRIVATE_KEY) are not configured."
            )
        private_key = self.private_key or ""
        now = int(time.time())
        payload = {
            "iat": now - 30,
            "exp": now + (8 * 60),
            "iss": self.app_id,
        }
        try:
            return jwt.encode(payload, private_key, algorithm="RS256")
        except Exception as exc:
            raise GitHubIntegrationError(f"Failed to generate GitHub App JWT: {exc}") from exc

    async def get_installation_token(self, installation_id: int) -> str:
        """Exchange App JWT for an installation access token."""
        app_jwt = self.generate_app_jwt()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{self.base_url}/app/installations/{installation_id}/access_tokens",
                headers=self._headers(app_jwt, bearer=True),
            )
        if resp.status_code != 201:
            raise GitHubIntegrationError(f"Failed to acquire installation token (HTTP {resp.status_code}): {resp.text}")
        return resp.json()["token"]

    async def get_installation(self, installation_id: int) -> Dict[str, Any]:
        """Fetch single GitHub App installation metadata and validate existence."""
        app_jwt = self.generate_app_jwt()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{self.base_url}/app/installations/{installation_id}",
                headers=self._headers(app_jwt, bearer=True),
            )
        if resp.status_code == 404:
            raise GitHubIntegrationError(
                f"GitHub App installation {installation_id} not found or uninstalled."
            )
        if resp.status_code != 200:
            raise GitHubIntegrationError(
                f"Failed to verify installation {installation_id} (HTTP {resp.status_code}): {resp.text}"
            )
        return resp.json()

    def validate_installation_permissions(self, permissions: Dict[str, Any]) -> None:
        """Ensure installation has minimum required contents & pull_requests write access."""
        contents = str(permissions.get("contents", "")).lower()
        prs = str(permissions.get("pull_requests", "")).lower()
        if contents != "write" or prs != "write":
            raise GitHubIntegrationError(
                "GitHub App installation lacks required repository permissions "
                f"(contents={contents or 'none'}, pull_requests={prs or 'none'}; 'write' required for both)."
            )

    async def revoke_installation_token(self, installation_token: str) -> bool:
        """Revoke an active GitHub App installation token on GitHub."""
        if not installation_token:
            return False
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.delete(
                    f"{self.base_url}/installation/token",
                    headers=self._headers(installation_token, bearer=False),
                )
            return resp.status_code in (204, 401)
        except Exception:
            return False

    def _raise_for_status(self, resp: httpx.Response, context: str, ok_codes: tuple[int, ...] = (200,)) -> None:
        if resp.status_code in ok_codes:
            return
        if resp.status_code == 401:
            raise GitHubIntegrationError(
                f"GitHub token expired, revoked, or unauthorized while {context} (HTTP 401)."
            )
        if resp.status_code == 403:
            raise GitHubIntegrationError(
                f"GitHub token lacks required repository/PR permissions while {context} (HTTP 403)."
            )
        if resp.status_code == 404:
            raise GitHubIntegrationError(
                f"GitHub resource not found or token access revoked while {context} (HTTP 404)."
            )
        raise GitHubIntegrationError(
            f"GitHub error while {context} (HTTP {resp.status_code}): {resp.text[:300]}"
        )

    async def list_installations(self) -> List[Dict[str, Any]]:
        if not self.is_configured:
            return []
        app_jwt = self.generate_app_jwt()
        installations: List[Dict[str, Any]] = []
        page = 1
        async with httpx.AsyncClient(timeout=15.0) as client:
            while True:
                resp = await client.get(
                    f"{self.base_url}/app/installations",
                    headers=self._headers(app_jwt, bearer=True),
                    params={"per_page": 100, "page": page},
                )
                if resp.status_code != 200:
                    raise GitHubIntegrationError(f"Failed to list installations: {resp.text}")
                data = resp.json()
                if not data:
                    break
                installations.extend(data)
                if len(data) < 100:
                    break
                page += 1
        return installations

    async def list_repositories(self, installation_id: int) -> List[Dict[str, Any]]:
        """List all repositories accessible to an installation with full pagination."""
        if not self.is_configured:
            return []
        token = await self.get_installation_token(installation_id)
        all_repositories: List[Dict[str, Any]] = []
        page = 1
        async with httpx.AsyncClient(timeout=20.0) as client:
            while True:
                resp = await client.get(
                    f"{self.base_url}/installation/repositories",
                    headers=self._headers(token, bearer=False),
                    params={"per_page": 100, "page": page},
                )
                if resp.status_code != 200:
                    raise GitHubIntegrationError(f"Failed to list repositories (HTTP {resp.status_code}): {resp.text}")
                data = resp.json()
                page_repos = data.get("repositories", [])
                if not page_repos:
                    break
                all_repositories.extend(page_repos)
                total_count = data.get("total_count", 0)
                if len(all_repositories) >= total_count or len(page_repos) < 100:
                    break
                page += 1
        return all_repositories

    async def list_pat_repositories(self, token: str) -> List[Dict[str, Any]]:
        """List all repositories accessible via PAT with full pagination."""
        all_repos: List[Dict[str, Any]] = []
        page = 1
        async with httpx.AsyncClient(timeout=20.0) as client:
            while True:
                resp = await client.get(
                    f"{self.base_url}/user/repos",
                    headers=self._headers(token, bearer=True),
                    params={
                        "per_page": 100,
                        "page": page,
                        "sort": "updated",
                        "affiliation": "owner,collaborator,organization_member",
                    },
                )
                if resp.status_code != 200:
                    self._raise_for_status(resp, "listing PAT repositories")
                page_data = resp.json()
                if not page_data or not isinstance(page_data, list):
                    break
                all_repos.extend(page_data)
                if len(page_data) < 100:
                    break
                page += 1
        return all_repos

    async def list_branches(self, repo_slug: str, token: str) -> List[Dict[str, Any]]:
        """List all branches for a repository with full pagination."""
        branches: List[Dict[str, Any]] = []
        page = 1
        async with httpx.AsyncClient(timeout=15.0) as client:
            while True:
                resp = await client.get(
                    f"{self.base_url}/repos/{repo_slug}/branches",
                    headers=self._headers(token, bearer=True),
                    params={"per_page": 100, "page": page},
                )
                if resp.status_code != 200:
                    self._raise_for_status(resp, f"listing branches for '{repo_slug}'")
                data = resp.json()
                if not data:
                    break
                branches.extend(data)
                if len(data) < 100:
                    break
                page += 1
        return branches

    async def get_branch_head_sha(self, repo_slug: str, branch: str, token: str) -> str:
        """Resolve exact HEAD commit SHA for a branch."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{self.base_url}/repos/{repo_slug}/git/ref/heads/{branch}",
                headers=self._headers(token, bearer=True),
            )
            if resp.status_code == 200:
                return resp.json()["object"]["sha"]
            if resp.status_code in (401, 403):
                self._raise_for_status(resp, f"resolving branch '{branch}' on '{repo_slug}'")
            # Check repository default branch if requested branch differs
            repo_resp = await client.get(
                f"{self.base_url}/repos/{repo_slug}",
                headers=self._headers(token, bearer=True),
            )
            if repo_resp.status_code != 200:
                self._raise_for_status(repo_resp, f"inspecting repository '{repo_slug}'")
            raise GitHubIntegrationError(f"Base branch '{branch}' not found on '{repo_slug}'.")

    async def download_archive_with_manifest(
        self,
        repo_slug: str,
        branch: str,
        token: str,
        expected_sha: Optional[str] = None,
    ) -> Tuple[str, Dict[str, str], List[Dict[str, Any]]]:
        """Download repository archive via GitHub API and return full entry manifest without exposing token.

        Returns: (resolved_base_sha, {relative_path: utf8_content}, archive_manifest_entries)
        """
        base_sha = expected_sha or await self.get_branch_head_sha(repo_slug, branch, token)
        async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
            resp = await client.get(
                f"{self.base_url}/repos/{repo_slug}/zipball/{base_sha}",
                headers=self._headers(token, bearer=True),
            )
        if resp.status_code != 200:
            self._raise_for_status(resp, f"downloading archive for {repo_slug}@{branch}")

        files: Dict[str, str] = {}
        manifest: List[Dict[str, Any]] = []
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                parts = info.filename.split("/", 1)
                if len(parts) < 2 or not parts[1]:
                    continue
                raw_rel = parts[1].replace("\\", "/")
                norm_rel = posixpath.normpath(raw_rel)
                unix_mode = (info.external_attr or 0) >> 16
                is_symlink = stat.S_ISLNK(unix_mode)
                if (
                    is_symlink
                    or "\x00" in raw_rel
                    or raw_rel.startswith("/")
                    or norm_rel in ("", ".", "..")
                    or norm_rel.startswith("../")
                    or "/../" in f"/{norm_rel}/"
                    or norm_rel == ".git"
                    or norm_rel.startswith(".git/")
                    or "/.git/" in norm_rel
                ):
                    manifest.append({
                        "file_path": raw_rel[:240],
                        "size_bytes": int(getattr(info, "file_size", 0) or 0),
                        "hydratable": False,
                        "reason": "Unsafe archive entry blocked (traversal, symlink, or .git)",
                    })
                    continue
                rel_path = norm_rel
                raw = zf.read(info)
                size_bytes = len(raw)
                if size_bytes > 2 * 1024 * 1024:
                    manifest.append({
                        "file_path": rel_path,
                        "size_bytes": size_bytes,
                        "hydratable": False,
                        "reason": "File exceeds 2MB archive hydration limit",
                    })
                    continue
                try:
                    files[rel_path] = raw.decode("utf-8")
                    manifest.append({
                        "file_path": rel_path,
                        "size_bytes": size_bytes,
                        "hydratable": True,
                        "reason": None,
                    })
                except UnicodeDecodeError:
                    if b"\x00" in raw[:4096]:
                        manifest.append({
                            "file_path": rel_path,
                            "size_bytes": size_bytes,
                            "hydratable": False,
                            "reason": "Binary or non-UTF8 file",
                        })
                        continue
                    try:
                        files[rel_path] = raw.decode("latin-1")
                        manifest.append({
                            "file_path": rel_path,
                            "size_bytes": size_bytes,
                            "hydratable": True,
                            "reason": None,
                        })
                    except Exception:
                        manifest.append({
                            "file_path": rel_path,
                            "size_bytes": size_bytes,
                            "hydratable": False,
                            "reason": "Unreadable character encoding",
                        })
                        continue
        return base_sha, files, manifest

    async def download_archive_files(
        self, repo_slug: str, branch: str, token: str
    ) -> Tuple[str, Dict[str, str]]:
        """Download repository archive via GitHub API without exposing token to sandbox.

        Returns: (resolved_base_sha, {relative_path: utf8_content})
        """
        base_sha, files, _ = await self.download_archive_with_manifest(repo_slug, branch, token)
        return base_sha, files

    async def commit_and_push_branch(
        self,
        repo_slug: str,
        token: str,
        branch_name: str,
        base_branch: str,
        expected_base_sha: Optional[str],
        commit_message: str,
        modified_or_added_files: Dict[str, str],
        deleted_files: Optional[List[str]] = None,
    ) -> str:
        """Create branch, tree (including deletions), and commit via GitHub Git Database API.

        Enforces stale-base check and never exposes credentials inside sandboxes.
        Returns the created commit SHA.
        """
        protected_branches = {"main", "master", "production", "prod"}
        if branch_name == base_branch or branch_name.strip().lower() in protected_branches:
            raise GitHubIntegrationError(f"Refusing to push directly to protected base branch '{branch_name}'.")

        headers = self._headers(token, bearer=True)
        async with httpx.AsyncClient(timeout=30.0) as client:
            current_base_sha = await self.get_branch_head_sha(repo_slug, base_branch, token)
            if expected_base_sha and current_base_sha != expected_base_sha:
                raise GitHubIntegrationError(
                    f"Base branch '{base_branch}' changed remotely ({expected_base_sha[:7]} -> {current_base_sha[:7]}). "
                    "Please retry to rebase onto the latest base commit."
                )

            commit_resp = await client.get(
                f"{self.base_url}/repos/{repo_slug}/git/commits/{current_base_sha}",
                headers=headers,
            )
            if commit_resp.status_code != 200:
                self._raise_for_status(commit_resp, f"fetching base commit {current_base_sha}")
            base_tree_sha = commit_resp.json()["tree"]["sha"]

            tree_items: List[Dict[str, Any]] = []
            for fpath, fcontent in modified_or_added_files.items():
                clean_path = fpath.replace("\\", "/").lstrip("/")
                blob_resp = await client.post(
                    f"{self.base_url}/repos/{repo_slug}/git/blobs",
                    headers=headers,
                    json={"content": fcontent, "encoding": "utf-8"},
                )
                self._raise_for_status(blob_resp, f"creating blob for {clean_path}", ok_codes=(200, 201))
                tree_items.append({
                    "path": clean_path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_resp.json()["sha"],
                })

            for dpath in deleted_files or []:
                clean_del = dpath.replace("\\", "/").lstrip("/")
                tree_items.append({
                    "path": clean_del,
                    "mode": "100644",
                    "type": "blob",
                    "sha": None,
                })

            if not tree_items:
                raise GitHubIntegrationError("Refusing to create empty commit with zero file changes.")

            tree_resp = await client.post(
                f"{self.base_url}/repos/{repo_slug}/git/trees",
                headers=headers,
                json={"base_tree": base_tree_sha, "tree": tree_items},
            )
            self._raise_for_status(tree_resp, "creating Git tree", ok_codes=(200, 201))
            new_tree_sha = tree_resp.json()["sha"]

            new_commit_resp = await client.post(
                f"{self.base_url}/repos/{repo_slug}/git/commits",
                headers=headers,
                json={
                    "message": commit_message,
                    "tree": new_tree_sha,
                    "parents": [current_base_sha],
                },
            )
            self._raise_for_status(new_commit_resp, "creating Git commit", ok_codes=(200, 201))
            new_commit_sha = new_commit_resp.json()["sha"]

            # Create branch if absent, or update existing task branch
            ref_check = await client.get(
                f"{self.base_url}/repos/{repo_slug}/git/ref/heads/{branch_name}",
                headers=headers,
            )
            if ref_check.status_code in (401, 403):
                self._raise_for_status(ref_check, f"checking branch '{branch_name}'")
            if ref_check.status_code == 200:
                upd_resp = await client.patch(
                    f"{self.base_url}/repos/{repo_slug}/git/refs/heads/{branch_name}",
                    headers=headers,
                    json={"sha": new_commit_sha, "force": True},
                )
                self._raise_for_status(upd_resp, f"updating branch '{branch_name}'")
            else:
                crt_resp = await client.post(
                    f"{self.base_url}/repos/{repo_slug}/git/refs",
                    headers=headers,
                    json={"ref": f"refs/heads/{branch_name}", "sha": new_commit_sha},
                )
                self._raise_for_status(crt_resp, f"creating branch '{branch_name}'", ok_codes=(200, 201))

        return new_commit_sha

    async def create_pull_request_with_token(
        self,
        repo_slug: str,
        token: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
    ) -> Dict[str, Any]:
        """Idempotently create or retrieve a real Pull Request on GitHub."""
        headers = self._headers(token, bearer=True)
        owner = repo_slug.split("/")[0]
        async with httpx.AsyncClient(timeout=20.0) as client:
            existing_resp = await client.get(
                f"{self.base_url}/repos/{repo_slug}/pulls",
                headers=headers,
                params={"head": f"{owner}:{head_branch}", "base": base_branch, "state": "open"},
            )
            if existing_resp.status_code in (401, 403):
                self._raise_for_status(existing_resp, f"listing Pull Requests on '{repo_slug}'")
            if existing_resp.status_code == 200 and existing_resp.json():
                return existing_resp.json()[0]

            resp = await client.post(
                f"{self.base_url}/repos/{repo_slug}/pulls",
                headers=headers,
                json={"title": title, "body": body, "head": head_branch, "base": base_branch},
            )
            if resp.status_code == 422:
                check_resp = await client.get(
                    f"{self.base_url}/repos/{repo_slug}/pulls",
                    headers=headers,
                    params={"head": f"{owner}:{head_branch}", "state": "all"},
                )
                if check_resp.status_code == 200 and check_resp.json():
                    return check_resp.json()[0]
            self._raise_for_status(resp, f"creating Pull Request on '{repo_slug}'", ok_codes=(200, 201))
            data = resp.json()
            if not data.get("html_url") or not data.get("number"):
                raise GitHubIntegrationError("GitHub PR response missing html_url or number.")
            return data

    async def create_pull_request(
        self,
        installation_id: int,
        repo_owner: str,
        repo_name: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str = "main",
    ) -> Dict[str, Any]:
        if not self.is_configured:
            raise GitHubIntegrationError(
                "GitHub App is not configured. Set GITHUB_APP_ID and GITHUB_PRIVATE_KEY."
            )
        token = await self.get_installation_token(installation_id)
        return await self.create_pull_request_with_token(
            repo_slug=f"{repo_owner}/{repo_name}",
            token=token,
            title=title,
            body=body,
            head_branch=head_branch,
            base_branch=base_branch,
        )

    async def get_pull_request(self, repo_slug: str, pr_number: int, token: str) -> Dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{self.base_url}/repos/{repo_slug}/pulls/{pr_number}",
                headers=self._headers(token, bearer=True),
            )
        if resp.status_code != 200:
            self._raise_for_status(resp, f"fetching PR #{pr_number} on '{repo_slug}'")
        return resp.json()
