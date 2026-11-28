"""Trust a test workspace the way the setup screen does: approve the digest of the list just read
(trust_review.approve, T-58). There is no unchecked trust call any more."""

from agent_dev.adapters import trust_review


def trust(root, actor: str = "local-user") -> dict:
    return trust_review.approve(root, trust_review.review(root)["digest"], actor)
