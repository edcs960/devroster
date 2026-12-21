"""Outbox sender, independent of task execution and with durable Discord nonce."""

import json
import os
import urllib.request

from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode


class DiscordOutboxSender:
    def __init__(self, channel_id, credential_ref="DISCORD_BOT_TOKEN", resolver=os.environ.get, masks=()):
        if not str(channel_id).isdigit():
            raise DomainError(ErrorCode.INVALID_INPUT, "Discord 채널 ID는 숫자여야 합니다. Discord에서 채널 ID를 복사해 넣으세요.")
        self.channel, self.ref, self.resolve = str(channel_id), credential_ref, resolver
        self.masks = tuple(masks)  # the complete registered list (D-20), applied again on send

    def __call__(self, delivery_key, payload):
        token = self.resolve(self.ref)
        if not token:
            raise DomainError(ErrorCode.AUTH_REQUIRED, "Discord 봇 토큰을 읽지 못했습니다(환경변수 " + self.ref + "). 그 환경변수에 토큰을 설정하세요.")
        nonce = str(int(delivery_key[:15], 16))
        # Mask the values before encoding: JSON escapes newlines and quotes, so a registered
        # value with them (a PEM key, a JSON credential) would no longer match afterwards.
        content = (
            f"{redact(str(payload.get('aggregate_id', '')), self.masks)}: "
            f"{redact(str(payload.get('kind', 'Workflow')), self.masks)}\n"
            + json.dumps(redact(payload.get("payload", {}), self.masks), ensure_ascii=False)
        )
        request = urllib.request.Request(
            f"https://discord.com/api/v10/channels/{self.channel}/messages",
            data=json.dumps(
                {
                    "content": content[:1900],
                    "nonce": nonce,
                    "enforce_nonce": True,
                    "allowed_mentions": {"parse": []},
                }
            ).encode(),
            headers={
                "Authorization": "Bot " + token,
                "Content-Type": "application/json",
                "User-Agent": "devroster/0.3",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.loads(response.read(12000))
        except OSError:
            raise DomainError(
                ErrorCode.EXTERNAL_TRANSIENT, "Discord로 알림을 보내지 못했습니다. 다음 발송 때 다시 시도합니다."
            ) from None
