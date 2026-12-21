"""T-182 D24: the Spec each product entry point hands to the isolation refuses DevRoster's screen ports,
and hides the account's launch-key folder and default browser profiles (D14, D3).

The test block of this worker is in ``ui_ports.reserved()`` while tests run, so a Spec that refuses it was
made with the ports carried (a Spec read back from JSON included), not only the fixed range of the profile.
"""

import os
from pathlib import Path

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_ipc
from agent_dev.core import ui_ports, user_places


def refuses_screens(spec) -> None:
    assert ui_ports.TEST_BLOCK and set(ui_ports.reserved()) <= set(spec.ui_ports), spec.ui_ports
    lines = G.darwin_profile(spec)[0].splitlines()
    for port in ui_ports.reserved():
        assert f'(deny network-outbound (remote ip "*:{port}"))' in lines, port
        assert f'(deny network-bind (local ip "*:{port}"))' in lines, port
    for port in sandbox_ipc.DEBUG_PORTS:
        assert f'(deny network-outbound (remote ip "*:{port}"))' in lines, port
    assert sandbox_ipc.BPF in lines
    account = Path(user_places.account_home())
    hidden = {os.path.realpath(p) for p in spec.protected_read}
    assert os.path.realpath(user_places.launch_root()) in hidden
    for place in user_places.BROWSERS_DARWIN + user_places.BROWSERS_LINUX:
        assert os.path.realpath(account / place) in hidden, place
