"""Trusted server-side model profiles. Secrets are referenced, never returned."""
import hashlib
import ipaddress
import json
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Profile:
    name: str
    provider: str
    base_url: str
    model: str
    vision_model: str = ""
    key_env: str = "GROUPGUARD_AI_KEY"
    timeout: int = 15
    concurrency: int = 2
    daily_tokens: int = 100000
    output_tokens: int = 256
    allow_private: bool = False

    @property
    def key(self):
        return os.getenv(self.key_env, "")

    @property
    def signature(self):
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True).encode()).hexdigest()[:20]

    def public(self):
        return {**{k: v for k, v in self.__dict__.items() if k not in ("key_env","base_url")},
                'key_configured':self.provider=='ollama' or bool(self.key)}

    def check_destination(self):
        """Check at request time, including DNS. Redirects and proxies are off."""
        parsed = urlsplit(self.base_url)
        if self.allow_private:
            return
        try:
            addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
                raise ValueError("model_endpoint_blocked")
        except (OSError, ValueError):
            raise ValueError("model_endpoint_blocked") from None


@dataclass
class AIConfig:
    profiles: dict = field(default_factory=dict)
    management: dict = field(default_factory=dict)
    queue_size: int = 32
    error: str = ""

    @classmethod
    def load(cls, path=None):
        if path is None:
            config=cls.load(os.getenv("GROUPGUARD_AI_CONFIG",""))
            spec=os.getenv("GROUPGUARD_OLLAMA","")
            if spec and "home" not in config.profiles and not config.error:
                try:
                    config.profiles["home"]=home_profile(spec)
                except ValueError:
                    pass  # An invalid shortcut must never disable existing profiles.
            return config
        if not path:
            return cls()
        try:
            source = Path(path)
            if os.name != "nt" and source.stat().st_mode & 0o077:
                raise ValueError("ai_config_permissions")
            if source.stat().st_size > 65536:
                raise ValueError("ai_config_size")
            raw = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(raw,dict) or not isinstance(raw.get('profiles',{}),dict):
                raise ValueError('invalid_ai_config')
            profiles = {}
            for name, item in raw.get("profiles", {}).items():
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", name) or not isinstance(item, dict):
                    raise ValueError("ai_profile_name")
                profile = Profile(name=name, **item)
                parsed = urlsplit(profile.base_url)
                if (profile.provider not in ("openai", "gemini", "deepseek", "compatible", "ollama")
                        or any(type(getattr(profile,k)) is not int for k in ('timeout','concurrency','daily_tokens','output_tokens'))
                        or type(profile.allow_private) is not bool
                        or parsed.scheme not in ("https", "http") or not parsed.hostname
                        or parsed.username or parsed.password or parsed.query or parsed.fragment
                        or parsed.scheme == "http" and not profile.allow_private
                        or not re.fullmatch(r"GROUPGUARD_AI_[A-Z0-9_]+", profile.key_env)
                        or not 1 <= profile.timeout <= 60 or not 1 <= profile.concurrency <= 8
                        or not 64 <= profile.output_tokens <= 2048 or not 0 <= profile.daily_tokens <= 100000000
                        or not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,120}", profile.model)
                        or profile.vision_model and not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,120}", profile.vision_model)):
                    raise ValueError("ai_profile_invalid")
                profiles[name] = profile
            size = raw.get("queue_size", 32)
            if type(size) is not int or not 1 <= size <= 128:
                raise ValueError("ai_queue_size")
            return cls(profiles, raw.get("management", {}), size)
        except (OSError, ValueError, TypeError, KeyError):
            # Never include source JSON, path, key value or parser exception.
            return cls(error="ai_configuration_unavailable")


def home_profile(spec):
    """The server shortcut accepts a Tailscale IPv4 peer, never a public endpoint."""
    host, model, *flags = spec.split(",")
    if (ipaddress.ip_address(host) not in ipaddress.ip_network("100.64.0.0/10")
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,119}", model)
            or "cloud" in model.lower() or flags not in ([],["vision"])):
        raise ValueError("invalid_home_model")
    return Profile("home", "ollama", f"http://{host}:11435", model,
                   vision_model=model if flags else "", allow_private=True, concurrency=1, timeout=60, output_tokens=512,
                   daily_tokens=500000)
