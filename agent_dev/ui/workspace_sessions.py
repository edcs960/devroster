"""Own loopback servers per project, without replacing an active workspace."""

import threading

from agent_dev.adapters.project_roots import protected_root_problem
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.workspace_registry import configuration_for, register_root, root_path, roots
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui import session


class WorkspaceSessions:
    def __init__(self, factory):
        # make_server(configuration, port=0) of the Studio server, handed in by its caller:
        # this module sits below the servers it starts.
        self.factory = factory
        self.lock = threading.RLock()
        self.servers = {}
        self.children = []
        self.closed = False
        self.owner = None  # the app's own server: a project opened from it shows its start notices too

    def bind(self, server, *, owner=False):
        root = str(ProjectSetup(server.studio.root).root)
        with self.lock:
            self.servers[root] = server
            if owner:
                self.owner = server
            server.studio.setup.workspace_sessions = self
            server.studio.workspace_sessions = self if owner else None

    def open(self, value, current):
        root = ProjectSetup(root_path(value)).root
        original_current = current
        if not root.is_dir():
            raise ValueError("폴더가 없거나 이동되었습니다. 기존 폴더를 다시 등록해주세요.")
        problem = protected_root_problem(root)
        if problem:  # registered before T-30 part 3: refuse before starting a server
            raise DomainError(ErrorCode.INVALID_INPUT, problem)
        current = str(ProjectSetup(current).root)
        if str(root) not in [current, *roots()]:
            raise ValueError("프로젝트 폴더를 먼저 등록해주세요.")
        # Resolve preparation state before starting anything or updating last-used state.
        configuration = configuration_for(root)
        settings = ProjectSetup(configuration).read()
        with self.lock:
            if self.closed:
                raise ValueError("작업 공간이 종료되었습니다. 앱을 다시 열어주세요.")
            server = self.servers.get(str(root))
            created = server is None
            thread = None
            try:
                if server is None:
                    server = self.factory(configuration, port=0)
                    if self.owner is not None:
                        server.studio.notices = self.owner.studio.notices  # T-182 D45
                    self.bind(server)
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    self.children.append((server, thread))
                # Keep the starting workspace reachable from the newly opened one.
                # (not when the starting folder is protected, e.g. the home folder of a first run:
                # moving from there to a real project must keep working)
                if root_path(current).is_dir() and not protected_root_problem(current):
                    register_root(original_current)
                register_root(configuration, remember=True)
            except Exception:
                # Only this attempt's new server belongs to the failed open.
                if created and server is not None:
                    self.servers.pop(str(root), None)
                    self.children = [pair for pair in self.children if pair[0] is not server]
                    try:
                        if thread is not None and thread.ident is not None:
                            server.shutdown()
                            thread.join(timeout=5)
                    finally:
                        try:
                            server.studio.close()
                        finally:
                            server.server_close()
                raise
            path = "/agent" if settings["revision"] > 0 else "/setup"
            # T-182 D6: a new origin has no tab key; a one-time key of that listener gives one in the
            # new tab the screen opens for it (setup.js), every time this is asked.
            base = f"http://127.0.0.1:{server.server_port}"
            return {"root": str(root), "url": session.launch_url(base, path, session.mint(server.server_port))}

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            children, self.children = self.children, []
        for server, thread in children:
            server.shutdown()
            server.studio.close()
            server.server_close()
            thread.join(timeout=5)
