"""The one list of secret file and folder names every boundary uses (T-30, audit #1).

The source explorer, the Claude settings deny rules, the Gemini policy and ignore file, and the
check after a code role all read these constants, so one name added here reaches all of them.
Pure data and functions: no file or environment access.
"""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

# Whole file names (case does not matter).
SECRET_NAMES = frozenset(
    {
        "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials.json", "service-account.json",
        ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials", ".pgpass", ".dockercfg",
    }
)
# Secret files that are also an install tool's settings (registry, token): a change is a dependency warning.
INSTALL_CONFIG_NAMES = frozenset({".npmrc", ".pypirc"})
# Name beginnings: ".env", ".env.local", ".envrc", ".env.example" (kept as wide as before).
SECRET_PREFIXES = (".env",)
# Name endings: private keys and key stores.
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
# Folder names at any depth.
SECRET_DIRS = frozenset({".ssh", "credentials", "secrets", ".aws", ".gnupg"})
# Paths under the user's home folder holding logins (folders unless marked as a file name).
HOME_SECRET_PATHS = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".config/gcloud", ".config/gh",
    ".password-store", ".netrc", ".npmrc", ".pypirc", ".git-credentials", "Library/Keychains",
    # Personal CLI homes: DevRoster runs the CLIs with its own homes, so it never needs these.
    ".claude", ".codex", ".gemini",
    # Other tools' logins at their default places (T-197). Left out, as they also hold build
    # settings a blocked read would break: .m2 and .gradle, .terraformrc (mirrors), .yarnrc(.yml)
    # (Yarn stops on an unreadable one) and .bundle/config.
    ".pgpass", ".dockercfg", ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials",
    ".config/git/credentials", ".config/hub", ".composer/auth.json", ".config/composer/auth.json",
    ".terraform.d/credentials.tfrc.json", ".cache/huggingface/token", ".huggingface/token",
    ".vault-token", ".my.cnf", ".s3cfg", ".boto", ".databrickscfg", ".pulumi/credentials.json",
    ".config/rclone", ".config/op", ".op",
)
HOME_SECRET_FILES = frozenset(
    {
        ".netrc", ".npmrc", ".pypirc", ".git-credentials",
        ".pgpass", ".dockercfg", ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials",
        ".config/git/credentials", ".config/hub", ".composer/auth.json", ".config/composer/auth.json",
        ".terraform.d/credentials.tfrc.json", ".cache/huggingface/token", ".huggingface/token",
        ".vault-token", ".my.cnf", ".s3cfg", ".boto", ".databrickscfg", ".pulumi/credentials.json",
    }
)
# What a shell reads when it starts or ends, what runs at login, and the shells' and REPLs' history
# (T-197): not secret stores, so only an isolated command is kept from reading them (no Claude
# rule, no project refusal). ZDOTDIR or XDG_CONFIG_HOME set elsewhere is not followed.
HOME_STARTUP_PATHS = (
    ".zshenv", ".zprofile", ".zshrc", ".zlogin", ".zlogout",
    ".zshenv.zwc", ".zprofile.zwc", ".zshrc.zwc", ".zlogin.zwc", ".zlogout.zwc",
    ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile",
    ".zsh_history", ".bash_history", ".python_history", ".node_repl_history", ".psql_history",
    ".mysql_history", ".lesshst",
    ".zhistory", ".histfile", ".sh_history", ".sqlite_history", ".irb_history", ".pry_history", ".rediscli_history",
    ".dbshell",  # T-198 D9
    ".config/fish", ".config/zsh", ".zsh_sessions", ".bash_sessions", ".local/share/fish", "Library/LaunchAgents",
    ".config/environment.d", ".config/systemd/user", ".config/autostart",
)
HOME_STARTUP_FOLDERS = frozenset(
    {
        ".config/fish", ".config/zsh", ".zsh_sessions", ".bash_sessions", ".local/share/fish", "Library/LaunchAgents",
        ".config/environment.d", ".config/systemd/user", ".config/autostart",
    }
)


def secret_file_name(name: str) -> bool:
    """A file name (one path part) that holds a secret."""
    lowered = str(name).lower()
    return lowered in SECRET_NAMES or lowered.startswith(SECRET_PREFIXES) or lowered.endswith(SECRET_SUFFIXES)


def secret_name(name: str) -> bool:
    """One path part that is a secret file name or a secret folder name."""
    return secret_file_name(name) or str(name).lower() in SECRET_DIRS


def secret_relative(path: str) -> bool:
    """A relative path (either separator) with a secret name in any part."""
    text = str(path)
    parts = PureWindowsPath(text).parts if "\\" in text else PurePosixPath(text).parts
    return any(secret_name(part) for part in parts if part not in ("", ".", "/"))
