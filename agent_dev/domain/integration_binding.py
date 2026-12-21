"""What a tool grant is bound to: the digest of an integration binding's approved fields."""

from agent_dev.domain.content import digest


def binding_digest(row):
    keys = {
        "provider",
        "transport",
        "endpoint",
        "command",
        "credential_ref",
        "scopes",
        "enabled",
        "local",
        "bound_arguments",
        "environment_keys",
        "operations",
        "oauth_client_id",
        "supported_client",
        "shared",
        "network",
    }
    # network: only an allowed one counts, so a binding approved before it existed stays valid (T-125)
    return digest({key: value for key, value in row.items() if key in keys and (key != "network" or value is True)})
