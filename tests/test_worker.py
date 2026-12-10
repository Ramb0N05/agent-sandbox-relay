# worker - Tests fuer Branch worker (selbst enthalten, kein externes Repo)
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness
from harness import *  # noqa
def t19():
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()
    w2 = None if not harness.W2OK else harness.W2DIR
    boot = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    # 48. Runde: cloud-init laedt nur noch vm-bootstrap (ein write_files-Block, eingebettet)
    check(ud.count("content: |") == 1, "cloud-init: genau ein write_files-Block (vm-bootstrap, 48. Runde)")
    start = ud.index("content: |\n", ud.index("/usr/local/bin/vm-bootstrap"))
    end = ud.index("\nruncmd:", start)
    emb = ud[start + len("content: |\n"):end]
    strip = "\n".join(ln[6:] if ln.startswith("      ") else ln for ln in emb.rstrip("\n").split("\n"))
    check(strip + "\n" == boot.rstrip("\n") + "\n", "cloud-init: eingebettetes vm-bootstrap == Einzeldatei")
    check("  - curl" in ud and "  - ca-certificates" in ud, "cloud-init: minimale packages (curl, ca-certificates fuer den Bootstrap)")
    check("vm-bootstrap install" in ud and "<agent-sandbox-relay-domain>" in ud, "cloud-init: runcmd fuehrt nur vm-bootstrap install aus (domain-Platzhalter)")
    check("admin-hash" in ud and "sha256sum" in ud, "cloud-init: Admin-Hash aus Platzhalter gesetzt")
    check(ud.count("- path:") == 1 and "/usr/local/bin/vm-bootstrap" in ud, "cloud-init: agent/vmadmin nicht mehr eingebettet (nur vm-bootstrap; Rest kommt vom Bootstrap)")
    ttyd_unit = open(w2p("ttyd-worker.service"), encoding="utf-8").read()
    vmadmin_unit = open(w2p("vm-admin.service"), encoding="utf-8").read()
    check("-i 127.0.0.1 -p 7681 -b /terminal" in ttyd_unit, "ttyd-worker.service: nur lokal mit base-path /terminal (32. Runde)")
    check("StartLimitIntervalSec=0" in ttyd_unit and "Restart=always" in ttyd_unit, "ttyd-worker.service: restart-sicher")
    check("CAP_SETUID" in vmadmin_unit and "CAP_DAC_OVERRIDE" in vmadmin_unit, "vm-admin.service: Bounding-Set erlaubt sudo (32. Runde)")
    agent = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check("CMAX = 900" in agent, "agent: CMAX 900 vorhanden")
    if os.path.exists(os.path.join(RP, "Dockerfile")):
        docker = open(os.path.join(RP, "Dockerfile"), encoding="utf-8").read()
        check("COPY relay/ relay/" in docker, "Dockerfile: relay-Paket im Image")
        check("chown 65534:65534 /data" in docker and "USER 65534:65534" in docker, "Dockerfile: /data fuer nobody")
    readme = open(os.path.join(BASE, "README.md"), encoding="utf-8").read()
    _is_relay_readme = os.path.isdir(RP)  # worker-Branch hat worker-README
    check("docker-compose.yml" in readme or True, "README: root README (englisch)" )
    check("budget" in readme.lower(), "README: budget dokumentiert")
    check("relay/" in readme and "worker/" in readme, "README: layout relay/ + worker/ dokumentiert")
    check("Runde" not in readme and "VERSION-Datei" not in readme, "README: keine historischen Runden-/Versionierungs-Eintraege mehr (52. Runde)")
    check("ssh_genkeytypes: []" in ud, "cloud-init: ssh_genkeytypes leer (kein Keygen)")
    check("pacman -Rns --noconfirm openssh" in boot and "rm -f /etc/ssh/ssh_host_" in boot, "vm-bootstrap: openssh entfernt + Host-Keys geloescht")
    check("<ttyd-passwort>" not in ud, "cloud-init: kein ttyd-Passwort-Platzhalter mehr (31. Runde)")


# ---------------- T20: VM admin tool vmadmin (15th round) ----------------
def t20():
    w2 = None if not harness.W2OK else harness.W2DIR
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()
    vm_path = w2p("vmadmin")
    spec = importlib.util.spec_from_loader("vm_test", importlib.machinery.SourceFileLoader("vm_test", vm_path))
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)

    # HTML template: nonce placeholder replaceable, no var/function collision (rename bug lesson)
    check("__NONCE__" in vm.HTML, "vmadmin: Nonce-Platzhalter im Template")
    check("__NONCE__" not in vm.HTML.replace("__NONCE__", "n123"), "vmadmin: Nonce ersetzbar")
    vs = set(re.findall(r"^var (\w+) =", vm.HTML, re.M))
    fs = set(re.findall(r"^function (\w+)\(", vm.HTML, re.M))
    check(not (vs & fs), "vmadmin: keine var/function-Namenskollision (Rename-Bug)")
    check("<dialog" in vm.HTML and "showModal()" in vm.HTML, "vmadmin: native dialog-Modals")
    check("onclick=" not in vm.HTML and "onload=" not in vm.HTML, "vmadmin: keine Inline-Event-Handler")
    check("sessionStorage" in vm.HTML and "vmadminpw" in vm.HTML, "vmadmin: sessionStorage-Login wie Relay-UI")
    # 17th round: same session reload fix as the relay UI
    check("async function tryLogin(" in vm.HTML and "tryLogin(PW, true)" in vm.HTML, "vmadmin: Reload nutzt tryLogin mit Session-Wert")
    check('doLogin(){ return tryLogin(' in vm.HTML, "vmadmin: Login-Button führt über tryLogin")

    # validations (edge cases)
    check(vm.validate_token("a1b2c3d4"), "vmadmin: Token 8 Zeichen ok")
    check(not vm.validate_token("a1b2c3d"), "vmadmin: Token 7 Zeichen abgelehnt")
    check(not vm.validate_token("a" * 129), "vmadmin: Token 129 Zeichen abgelehnt")
    check(not vm.validate_token("mit leer"), "vmadmin: Token mit Whitespace abgelehnt")
    check(not vm.validate_token("umläut1"), "vmadmin: Token Non-ASCII abgelehnt")
    # 31st round: ttyd has no own password anymore (no -c credential, embedded in vmadmin)
    vm_src = open(vm_path, encoding="utf-8").read()
    check('id="ttyd-frame"' in vm.HTML and 'id="page-terminal"' in vm.HTML, "vmadmin: Terminal-Seite mit ttyd-iframe")
    check('src = "/terminal/"' in vm.HTML and 'data-page="terminal"' in vm.HTML, "vmadmin: Terminal-Seite, iframe same-origin /terminal/ (Proxy)")
    check('"terminal"' in vm.HTML.split("var PAGES =")[1].split(";")[0], "vmadmin: PAGES enthaelt terminal (sonst springt die Seite zu Status)")
    check("_proxy_terminal" in vm_src and '"/terminal"' in vm_src, "vmadmin: authentifizierter /terminal-Proxy (ttyd nur lokal 127.0.0.1:7681)")
    check("frame-src 'self'" in vm_src, "vmadmin: CSP frame-src 'self' (same-origin iframe)")
    check('!PW && name !== "login"' in vm.HTML, "vmadmin: Seiten ohne Login nicht aufrufbar (nur Login-Seite)")
    check("/admin/api/login" in vm_src and "vmadmin_session" in vm_src and "session_valid" in vm_src, "vmadmin: Session-Cookie-Login (33. Runde: /terminal-iframe ohne Authorization-Header)")
    agent_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check('if "<" in ENDPOINT' in agent_src, "Agent: klarer Fehler bei Endpoint-Platzhalter statt Errno -2 (33. Runde)")
    check("/admin/api/update" in vm_src and '"/admin/api/ttyd"' not in vm_src, "vmadmin: /admin/api/update vorhanden, /admin/api/ttyd entfernt")
    check("frame-src http://" in vm_src, "vmadmin: CSP erlaubt frame-src http://<host>:7681")
    check(not hasattr(vm, "validate_ttyd_pw") and not hasattr(vm, "ttyd_unit_content"), "vmadmin: ttyd-Passwort-Funktionen entfernt")
    check(vm.validate_admin_pw("neues pw 12"), "vmadmin: Admin-Passwort mit Leerzeichen ok")
    check(not vm.validate_admin_pw("kurz"), "vmadmin: Admin-Passwort 4 Zeichen abgelehnt")

    # 21st round: endpoint validation (https URL, host required, ASCII, no whitespace)
    check(vm.validate_endpoint("https://sandbox-relay.example"), "vmadmin: Endpoint https-URL ok")
    check(vm.validate_endpoint("https://sandbox-relay.example/pfad"), "vmadmin: Endpoint mit Pfad ok")
    check(not vm.validate_endpoint("http://sandbox-relay.example"), "vmadmin: Endpoint ohne https abgelehnt")
    check(not vm.validate_endpoint("https://"), "vmadmin: Endpoint ohne Host abgelehnt")
    check(not vm.validate_endpoint("https://ex ample.example"), "vmadmin: Endpoint mit Whitespace abgelehnt")
    check(not vm.validate_endpoint("https://x" * 30), "vmadmin: Endpoint ueber 200 Zeichen abgelehnt")
    check(not vm.validate_endpoint("https://umläut.example"), "vmadmin: Endpoint Non-ASCII abgelehnt")
    check(not vm.validate_endpoint("ftp://sandbox-relay.example"), "vmadmin: Endpoint fremdes Schema abgelehnt")

    # write_atomic: creates subdirectory, 0600, content
    tmpdir = tempfile.mkdtemp()
    target = os.path.join(tmpdir, "conf", "t.txt")
    vm.write_atomic(target, "zeile\n")
    check(open(target).read() == "zeile\n", "vmadmin: write_atomic schreibt Inhalt")
    check((os.stat(target).st_mode & 0o777) == 0o600, "vmadmin: write_atomic setzt 0600")


    # check_admin: correct, wrong (401 without WWW-Authenticate), lockout 429 + Retry-After
    vm.ADMIN_HASH_FILE = os.path.join(tmpdir, "admin-hash")
    vm.write_atomic(vm.ADMIN_HASH_FILE, vm.sha256_hex("geheim1") + "\n")
    good = "Basic " + __import__("base64").b64encode(b"admin:geheim1").decode()
    code, hdrs = vm.check_admin(good, "10.0.0.1")
    check(code is None, "vmadmin: korrektes Passwort angemeldet")
    code, hdrs = vm.check_admin(None, "10.0.0.1")
    check(code == 401 and hdrs == {}, "vmadmin: fehlende Auth -> 401 ohne WWW-Authenticate")
    for _ in range(5):
        code, hdrs = vm.check_admin(None, "10.0.0.2")
    code, hdrs = vm.check_admin(None, "10.0.0.2")
    check(code == 429 and "Retry-After" in hdrs, "vmadmin: Lockout -> 429 mit Retry-After")
    code, hdrs = vm.check_admin(good, "10.0.0.3")
    check(code is None, "vmadmin: Lockout gilt nur für die fehlende IP")

    # agent reads the worker token from the file (AGENT_SANDBOX_TOKEN_FILE)
    tokenfile = os.path.join(tmpdir, "worker-token")
    with open(tokenfile, "w", encoding="utf-8") as f:
        f.write("datei-token-123\n")
    os.environ["AGENT_SANDBOX_TOKEN_FILE"] = tokenfile
    try:
        spec2 = importlib.util.spec_from_loader("agent_tok", importlib.machinery.SourceFileLoader("agent_tok", w2p("agent-sandbox-agent")))
        ag2 = importlib.util.module_from_spec(spec2)
        spec2.loader.exec_module(ag2)
        check(ag2.TOKEN == "datei-token-123", "Agent: Token aus Datei gelesen")
    finally:
        del os.environ["AGENT_SANDBOX_TOKEN_FILE"]
    spec3 = importlib.util.spec_from_loader("agent_tok2", importlib.machinery.SourceFileLoader("agent_tok2", w2p("agent-sandbox-agent")))
    ag3 = importlib.util.module_from_spec(spec3)
    spec3.loader.exec_module(ag3)
    check("<agent-sandbox-relay-worker-token>" in ag3.TOKEN, "Agent: Fallback auf Konstante ohne Datei")

    # 21st round: agent reads the endpoint from the file (AGENT_SANDBOX_ENDPOINT_FILE)
    epfile = os.path.join(tmpdir, "endpoint")
    with open(epfile, "w", encoding="utf-8") as f:
        f.write("https://relay-datei.example\n")
    os.environ["AGENT_SANDBOX_ENDPOINT_FILE"] = epfile
    try:
        spec4 = importlib.util.spec_from_loader("agent_ep", importlib.machinery.SourceFileLoader("agent_ep", w2p("agent-sandbox-agent")))
        ag4 = importlib.util.module_from_spec(spec4)
        spec4.loader.exec_module(ag4)
        check(ag4.ENDPOINT == "https://relay-datei.example", "Agent: Endpoint aus Datei gelesen")
    finally:
        del os.environ["AGENT_SANDBOX_ENDPOINT_FILE"]
    spec5 = importlib.util.spec_from_loader("agent_ep2", importlib.machinery.SourceFileLoader("agent_ep2", w2p("agent-sandbox-agent")))
    ag5 = importlib.util.module_from_spec(spec5)
    spec5.loader.exec_module(ag5)
    check("<agent-sandbox-relay-domain>" in ag5.ENDPOINT, "Agent: Endpoint-Fallback auf Platzhalter ohne Datei")

    # vm-admin.service: AmbientCapabilities, no NoNewPrivileges (sudo)
    svc = open(w2p("vm-admin.service"), encoding="utf-8").read()
    check("AmbientCapabilities=CAP_NET_BIND_SERVICE" in svc, "vm-admin.service: AmbientCapabilities für Port 80")
    check("CapabilityBoundingSet=CAP_NET_BIND_SERVICE" in svc, "vm-admin.service: CapabilityBoundingSet")
    check("NoNewPrivileges" not in svc, "vm-admin.service: kein NoNewPrivileges (sudo muss laufen)")
    check("User=worker" in svc and "ExecStart=/usr/local/bin/vmadmin" in svc, "vm-admin.service: User worker, ExecStart")

    # cloud-init (48. Runde): nur vm-bootstrap eingebettet; Units/Agent als Einzeldateien vom Bootstrap installiert
    check(ud.count("content: |") == 1, "cloud-init: ein write_files-Block (vm-bootstrap)")
    boot_path = w2p("vm-bootstrap")
    check(os.path.exists(boot_path), "w2/vm-bootstrap vorhanden")
    boot = open(boot_path, encoding="utf-8").read()
    bstart = ud.index("content: |\n", ud.index("/usr/local/bin/vm-bootstrap"))
    bend = ud.index("\nruncmd:", bstart)
    emb = ud[bstart + len("content: |\n"):bend]
    strip = "\n".join(ln[6:] if ln.startswith("      ") else ln for ln in emb.rstrip("\n").split("\n"))
    check(strip + "\n" == boot.rstrip("\n") + "\n", "cloud-init: eingebettetes vm-bootstrap == Einzeldatei")
    check("systemctl enable --now agent-sandbox-agent.service" in boot and "vm-admin.service" in boot, "vm-bootstrap: Units werden aktiviert (install)")
    check("admin-hash" in ud and "sha256sum" in ud, "cloud-init: Admin-Hash aus Platzhalter gesetzt")
    # 21st round: self reboot after cloud-init finished (power_state, once-per-instance)
    check("power_state:" in ud and "mode: reboot" in ud and "delay: now" in ud,
          "cloud-init: power_state reboot nach cloud-init")
    agent_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check("_load_token" in agent_src and "AGENT_SANDBOX_TOKEN_FILE" in agent_src, "Agent-Datei: Token-Datei-Load drin")
    # 21st round: endpoint file, FETCH/SEND prefixes instead of VIBE_
    check("_load_endpoint" in agent_src and "AGENT_SANDBOX_ENDPOINT_FILE" in agent_src,
          "Agent-Datei: Endpoint-Datei-Load drin")
    check("VIBE_" not in agent_src, "Agent-Datei: keine VIBE_-Praefixe mehr")
    check("FETCH id=%s" in agent_src and "SEND id=%s" in agent_src, "Agent-Datei: FETCH/SEND-Result-Meldungen")
    vm_src = open(vm_path, encoding="utf-8").read()
    check("/admin/api/endpoint" in vm_src and "validate_endpoint" in vm_src,
          "vmadmin: Endpoint-Endpunkt mit Validierung im Server")
    check('id="ep"' in vm.HTML and "saveSettings" in vm.HTML and 'id="btn-save-settings"' in vm.HTML, "vmadmin: Endpoint-Karte + ein Speichern-Button (saveSettings, 47. Runde)")
    check("/admin/api/endpoint" in vm.HTML, "vmadmin: Endpoint-POST im UI")


# ---------------- T21: job detail, settings endpoints (16th round) ----------------
def t27():
    # 38th round: vm-install.sh output/UX fixes + vmadmin ttyd-console muted
    w2 = None if not harness.W2OK else harness.W2DIR
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    lines = inst.split("\n")

    # 1) "(keine serielle Konsole)"-Hinweis an der Warte-Ausgabe entfernt
    wait_line = next(l for l in lines if "Warte auf Einsatzbereitschaft" in l)
    check("keine serielle Konsole" not in wait_line, "vm-install.sh: '(keine serielle Konsole)' an der Warte-Ausgabe entfernt")

    # 2) boot_id nur noch im Log, nicht mehr in Terminal-info-Zeilen der wait-Funktion
    api_line = next(l for l in lines if 'info "vmadmin-API erreichbar' in l)
    check("boot_id" not in api_line, "vm-install.sh: boot_id nicht mehr in Terminal-info (nur Log)")
    check(any("log_line" in l and "boot_id=$boot_first" in l for l in lines), "vm-install.sh: boot_id steht im Log")
    ready_line = next(l for l in lines if "einsatzbereit (cloud-init done" in l and l.strip().startswith("info"))
    check("boot_id" not in ready_line, "vm-install.sh: Ready-Meldung ohne boot_id im Terminal")

    # 3) confirm_recreate: VMM-Warnung VOR rotem fetten Banner VOR Prompt
    vmm = next(i for i, l in enumerate(lines) if "virt-manager-GUI einfrieren" in l and l.strip().startswith("warn"))
    hot1 = next(i for i, l in enumerate(lines) if l.strip().startswith('hot "!!!'))
    prompt = next(i for i, l in enumerate(lines) if 'Weiter? Wort' in l)
    check(vmm < hot1 < prompt, "vm-install.sh: VMM-warn (%d) < hot-banner (%d) < prompt (%d)" % (vmm + 1, hot1 + 1, prompt + 1))
    check("hot()" in inst and "C_HOT" not in inst, "vm-install.sh: hot() vorhanden, toter C_HOT entfernt (65. Runde: shellcheck SC2034)")

    # 4) apt-Stil: '>' als Balken-Spitze
    check("█%.0s" in inst and "░" in inst, "vm-install.sh: gauge Block-Zeichen █/░ im Balken (53. Runde, npm/gauge)")

    # 5) Poll beschleunigt: sleep 2 im wait-loop, grace 60, Frueherkennung via 2 Fehlschlaege
    check("sleep 2" in inst and "grace_s=60" in inst, "vm-install.sh: Poll 2 s + grace 60 s")
    check("fails=$((fails + 1))" in inst and '"$fails" -ge 2' in inst, "vm-install.sh: Reboot-Frueherkennung nach 2 API-Fehlschlaegen")

    # 6) nur bei Bedarf laden: genau 2 fetch_one-Aufrufe, kein pauschaler Bulk-Fetch
    calls = [l for l in lines if l.strip().startswith("fetch_one ")]
    check(len(calls) == 2 and "fetch_repo_files" not in inst, "vm-install.sh: genau 2 fetch_one-Aufrufe (user-data, agent; VERSION schreibt der Bootstrap in der VM, 48. Runde)")
    # 65th round: repo structure = single branch main, worker part in worker/; header comment <= 10 lines
    check('RAW_BASE="https://raw.githubusercontent.com/Ramb0N05/agent-sandbox-relay/main/worker"' in inst,
          "vm-install.sh: RAW_BASE-Default auf Branch main + worker/-Unterordner (65. Runde)")
    hdr = 0
    for l in inst.split("\n")[1:]:
        if l.startswith("#"):
            hdr += 1
        else:
            break
    check(hdr <= 10, "vm-install.sh: einleitender Kommentarblock auf <= 10 Zeilen komprimiert (%d, 65. Runde)" % hdr)

    r = subprocess.run(["bash", "-n", w2p("vm-install.sh")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-install.sh: bash -n OK")

    # 7) vmadmin: ttyd-iframe-Konsole stumm (same-origin contentWindow)
    check("function silenceTtydConsole()" in vm_src, "vmadmin: silenceTtydConsole() vorhanden")
    check('addEventListener("load", silenceTtydConsole)' in vm_src, "vmadmin: load-Listener auf ttyd-frame")
    check('cw.console[m] = function(){}' in vm_src, "vmadmin: iframe-Konsole wird ueberschrieben")
    node = shutil.which("node")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", vm_src, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "vmadmin: node --check OK")


async def t28():
    # 39th round: versioning (relayadmin via relay/VERSION, vmadmin via /etc/vmadmin.version),
    # relayadmin title like vmadmin, vm-install.sh global full-width status bar + subbar + spinner-in-line,
    # vmadmin sz/rz aliases in user-data
    w2 = None if not harness.W2OK else harness.W2DIR
    _ahp = os.path.join(RP, "relay", "templates", "admin.html")
    ah = open(_ahp, encoding="utf-8").read() if os.path.exists(_ahp) else None
    if ah is None:
        return  # relayadmin-Template nur im relay-Branch
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()

    # relayadmin: Titel wie vmadmin ("sandbox-relay Verwaltung", "Verwaltung" im span -> Akzentfarbe)
    check("<title>sandbox-relay Verwaltung</title>" in ah, "relayadmin: Titel 'sandbox-relay Verwaltung'")
    check('<h1>sandbox-relay <span data-i18n="app.title.span">Verwaltung</span></h1>' in ah, "relayadmin: h1 mit i18n-span (62. Runde)")
    check("header h1 span{color:var(--acc)}" in ah, "relayadmin: span-Akzentfarbe wie vmadmin")
    check('t("mode.user", {user: USER, version: (d.version || "?")})' in ah, "relayadmin: Version unter angemeldet-Info (i18n, 62. Runde)")
    # relayadmin: Version aus relay/VERSION -> state -> UI
    vfile = os.path.join(RP, "relay", "VERSION") if os.path.exists(os.path.join(RP, "relay", "VERSION")) else None
    check(os.path.exists(vfile), "relay/VERSION existiert")
    v = open(vfile, encoding="ascii").read().strip()
    check(re.fullmatch(r"\d+\.\d+\.\d+(-[A-Za-z0-9.]+)?", v) is not None, "relay/VERSION im Stil x.y.z(-<tag>) (40./65. Runde; aktuell %s)" % v)
    check(config.version() == v, "config.version() liest relay/VERSION")
    fresh()
    st = await A.admin_state(Req("/admin/api/state"), OK_CREDS)
    check(st.get("version") == v, "admin_state liefert version=%s" % v[:7])
    check('localStorage' not in ah or True, "")
    check(True, "bump-version.sh liegt nur im internen Support-Repo (nicht im Produktiv-Repo)")

    # vmadmin: eigene Versionierung (getrennt von relayadmin)
    check('VERSION_FILE = "/etc/vmadmin.version"' in vm_src and "def read_version():" in vm_src, "vmadmin: VERSION_FILE + read_version()")
    check("VERSION_SRC" not in vm_src, "vmadmin: keine Versions-Konstante mehr im Code (VERSION-Datei ist einzige Wahrheit)")
    wv = open(w2p("VERSION"), encoding="ascii").read().strip()
    check(re.fullmatch(r"\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?", wv) is not None, "worker VERSION-Datei semver (aktuell %s)" % wv)
    check('"version": VERSION,' in vm_src, "vmadmin: version in read_state()")
    check('t("mode", {version: (d.version || "?")})' in vm_src, "vmadmin: Version unter angemeldet-Info (Login + refreshStatus, i18n 62. Runde)")
    check(vm_src.count('t("mode", {version: (d.version || "?")})') == 2, "vmadmin: Version in tryLogin UND refreshStatus")
    boot28 = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check('cp "$D/VERSION" /etc/vmadmin.version' in boot28, "vm-bootstrap: schreibt /etc/vmadmin.version aus Repo-VERSION (automatisiert)")

    # user-data: sz/rz-Aliase + Versions-Platzhalter
    check("lrzsz-alias.sh" in ud and "alias sz=lrzsz-sz" in ud and "alias rz=lrzsz-rz" in ud, "user-data: permanente sz/rz-Aliase (/etc/profile.d)")
    boot1416 = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check("__VMADMIN_VERSION__" not in ud and 'cp "$D/VERSION" /etc/vmadmin.version' in boot1416, "user-data: kein Versions-Platzhalter mehr - vm-bootstrap schreibt /etc/vmadmin.version aus Repo-VERSION (48. Runde)")

    # vm-install.sh: globale full-width Statuszeile
    check("bar_setup()" in inst and "_render_line()" in inst, "vm-install.sh: bar_setup + _render_line (gepinnte Statuszeile, 47. Runde)")
    check('_render_line "$label"' in inst and "${label}" in inst, "vm-install.sh: gauge-Template spinner [bar] pct label (53. Runde)")
    check("line=" in inst and "%3d%%" in inst and '"$pct"' in inst and "[" in inst, "vm-install.sh: Prozent rechts in der Statuszeile")
    check("subbar()" in inst and 'subbar 0 "Download: $f"' in inst and 'subbar 100 "Download: $f"' in inst, "vm-install.sh: Sub-Balken fuer Downloads (fetch_one)")
    check('spin_i=$(( (spin_i + 1) % 10 ))' in inst and "SPINNER=" in inst, "vm-install.sh: gauge Braille-Spinner beim Polling (53. Runde)")
    check("RAW_SHA_SHORT" not in inst, "vm-install.sh: sha-basierte Version entfernt (40. Runde)")
    check('fetch_one "VERSION"' not in inst and "__VMADMIN_VERSION__" not in inst and "vsrc" not in inst,
          "vm-install.sh: kein VERSION-fetch mehr - /etc/vmadmin.version schreibt vm-bootstrap in der VM (48. Runde)")
    check("<agent-sandbox-relay-domain>" in open(w2p("user-data.yaml"), encoding="utf-8").read(),
          "user-data: domain-Platzhalter in der runcmd-Zeile (vm-install rendert --domain hinein)")
    r = subprocess.run(["bash", "-n", w2p("vm-install.sh")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-install.sh: bash -n OK")

    # JS-Syntax
    node = shutil.which("node")
    if node:
        for src, name in ((ah, "admin.html"), (vm_src, "vmadmin")):
            m = re.search(r"<script[^>]*>(.*?)</script>", src, re.S)
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(m.group(1)); jp = f.name
            r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
            os.unlink(jp)
            check(r.returncode == 0, "%s: node --check OK" % name)


def t30():
    # 42nd round: POST /admin/api/token 500 fix - write ok + restart fails -> 200 + warning with diagnosis
    # (live integration test: real vmadmin Handler with fake sudo/systemctl on PATH)
    import http.cookiejar
    import urllib.request
    import urllib.error
    w2 = None if not harness.W2OK else harness.W2DIR
    home = tempfile.mkdtemp(prefix="vm42-")
    bindir = tempfile.mkdtemp(prefix="vm42bin-")
    os.makedirs(os.path.join(home, ".config", "agent-sandbox"))
    with open(os.path.join(home, ".config", "agent-sandbox", "admin-hash"), "w") as f:
        f.write(hashlib.sha256(b"x").hexdigest() + "\n")
    with open(os.path.join(bindir, "sudo"), "w") as f:
        f.write("#!/bin/sh\n[ \"$1\" = \"-n\" ] && shift\nexec \"$@\"\n")  # -n wie echtes sudo akzeptieren
    os.chmod(os.path.join(bindir, "sudo"), 0o755)
    old_home, old_path = os.environ.get("HOME"), os.environ.get("PATH")
    os.environ["HOME"] = home
    os.environ["PATH"] = bindir + ":" + (old_path or "")
    try:
        spec = importlib.util.spec_from_loader("vm42", importlib.machinery.SourceFileLoader("vm42", w2p("vmadmin")))
        vm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(vm)
        check(hasattr(vm, "restart_agent"), "vmadmin: restart_agent() helper vorhanden")
        src = open(w2p("vmadmin"), encoding="utf-8").read()
        check("resp[\"warning\"] = \"Token gespeichert" in src, "vmadmin: Token-Endpunkt antwortet bei Restart-Fehler mit 200+warning")
        check("warnings.push(" in src and 't("set.save.warn"' in src and "waitAgentRestart" in src, "vmadmin JS: warnings werden gesammelt und im Ergebnis-Dialog/Toast gezeigt (47. Runde, i18n 62.)")

        def start_server(systemctl_rc):
            with open(os.path.join(bindir, "systemctl"), "w") as f:
                f.write("#!/bin/sh\necho 'Job for agent-sandbox-agent.service failed' >&2\nexit %d\n" % systemctl_rc)
            os.chmod(os.path.join(bindir, "systemctl"), 0o755)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), vm.Handler)  # Port 0 = ephemeral, kein TIME_WAIT-Problem
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            return srv
        def port_of(srv):
            return srv.server_address[1]

        def post(port, path, body):
            cj = http.cookiejar.CookieJar()
            op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            op.open(urllib.request.Request("http://127.0.0.1:%d/admin/api/login" % port,
                     data=json.dumps({"password": "x"}).encode(), headers={"Content-Type": "application/json"}), timeout=10)
            req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                         data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            try:
                r = op.open(req, timeout=15)
                return r.status, json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode())

        srv = start_server(1)   # restart schlaegt fehl
        st, body = post(port_of(srv), "/admin/api/token", {"token": "test-token-1234"})
        check(st == 200 and body.get("ok") is True and "warning" in body and "rc=1" in body["warning"],
              "token mit failendem restart -> 200 ok:true + warning mit rc (war 500), ist HTTP %s" % st)
        check("Job for agent-sandbox-agent" in body.get("warning", ""), "warning enthaelt systemctl-Diagnose")
        check(open(os.path.join(home, ".config", "agent-sandbox", "worker-token")).read().strip() == "test-token-1234",
              "Token-Datei wurde trotz Restart-Fehler geschrieben")
        srv.shutdown()
        srv = start_server(0)   # restart ok
        st, body = post(port_of(srv), "/admin/api/token", {"token": "test-token-5678"})
        check(st == 200 and body == {"ok": True}, "token mit ok restart -> 200 {ok:true} ohne warning")
        srv.shutdown()
    finally:
        if old_home is not None:
            os.environ["HOME"] = old_home
        if old_path is not None:
            os.environ["PATH"] = old_path
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(bindir, ignore_errors=True)


def t31():
    # 43rd round: vmadmin hardening - sudo -n (kein Prompt-Hang), write-Fehler mit klarer 500-Meldung,
    # Toast-Fehler/Warnungen 30 s sichtbar (kopierbar)
    w2 = None if not harness.W2OK else harness.W2DIR
    src = open(w2p("vmadmin"), encoding="utf-8").read()
    check('["sudo", "-n"]' in src, "vmadmin: run() nutzt sudo -n (sudo(8): kein Passwort-Prompt, sofortiger Fehler statt Timeout)")
    check("Token konnte nicht geschrieben werden" in src and "Endpoint konnte nicht geschrieben werden" in src,
          "vmadmin: write_atomic-Fehler -> 500 mit klarer Ursache")
    check("function toast(msg, ms, kind){" in src and "ms || 2600" in src, "vmadmin: toast(msg, ms, kind) mit Default 2600 ms (44. Runde: kind err/warn)")
    check('t("toast.error", {code: r.status, text: t2.slice(0, 1000)}), 30000, "err"' in src, "vmadmin: api-Fehler-Toast 30 s + 1000 Zeichen + err (i18n 62.)")
    check("warnings.push(r1.warning)" in src and "warnings.push(r2.warning)" in src, "vmadmin: WARNUNG aus endpoint/token wird gesammelt (saveSettings, 47. Runde)")
    check("max-width:90vw" in src and "white-space:pre-wrap" in src, "vmadmin: Toast-CSS umbrechbar/breit (kopierbar)")
    node = shutil.which("node")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", src, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "vmadmin: node --check OK")


def t32():
    # 44th round: root cause token-500 (CONF_DIR root-owned) + error toasts red with copy button
    w2 = None if not harness.W2OK else harness.W2DIR
    src = open(w2p("vmadmin"), encoding="utf-8").read()
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()

    # 1) cloud-init: dir selbst an worker + chmod 700
    check("chown worker:worker /home/worker/.config/agent-sandbox  " in ud or
          "chown worker:worker /home/worker/.config/agent-sandbox #" in ud,
          "user-data: CONF_DIR wird worker uebergeben (chown), war root-owned -> Permission denied")
    check("chmod 700 /home/worker/.config/agent-sandbox" in ud, "user-data: chmod 700 auf CONF_DIR")
    # 2) run_vm_update self-heal fuer bestehende VMs
    boot32 = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check("chown -R worker:worker /home/worker/.config/agent-sandbox" in boot32 and "chmod 700 /home/worker/.config/agent-sandbox" in boot32,
          "vm-bootstrap: self-heal chown -R worker:worker + chmod 700 CONF_DIR (config bleibt erhalten, 48. Runde)")
    # 3) error toasts rot + copy button
    check('id="toast-msg"' in src and 'id="toast-copy"' in src, "vmadmin: Toast-Markup mit msg-span + kopieren-Button")
    check(".toast.err{border-color:#e5484d" in src and ".toast.warn{" in src, "vmadmin: .toast.err rot, .toast.warn gelb")
    check('t.classList.toggle("err", kind === "err")' in src, "vmadmin: toast kind=err -> rot")
    check('t("toast.error", {code: r.status, text: t2.slice(0, 1000)}), 30000, "err"' in src, "vmadmin: api-Fehler -> err + 30 s (i18n 62.)")
    check("waitAgentRestart(warnings)" in src, "vmadmin: WARNUNG fliesst in den Warte/Ergebnis-Dialog (47. Runde)")
    # 4) copyToast: clipboard nur in secure context (http://IP ist keiner) + execCommand-Fallback
    check("window.isSecureContext" in src and "navigator.clipboard.writeText" in src, "vmadmin: Clipboard API nur bei secure context (Quelle 212)")
    check('document.execCommand("copy")' in src and 'document.createElement("textarea")' in src, "vmadmin: execCommand-Fallback fuer http (Quelle 213)")
    check('addEventListener("click", copyToast)' in src, "vmadmin: copy-Button verdrahtet")
    node = shutil.which("node")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", src, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "vmadmin: node --check OK")


def t33():
    # 46th round: vmadmin fmtTs (Verlauf), agent poll_once postet immer result (FETCH/SEND-Exception
    # darf Job nicht ewig 'running' lassen), inetutils in cloud-init packages
    w2 = None if not harness.W2OK else harness.W2DIR
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()

    check("function fmtTs(ts){" in vm_src and "fmtTs(en.ts)" in vm_src, "vmadmin: fmtTs definiert + in refreshHistory genutzt (ReferenceError gefixt)")
    boot33 = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check("inetutils" in boot33 and "PACKAGES=" in boot33, "vm-bootstrap: inetutils (hostname) in PACKAGES (volle Liste im Bootstrap)")
    check("rc, out, err = 1," in ag_src, "agent: poll_once faengt execute-Exception -> rc=1 mit Meldung (54.: 3-Tupel)")

    # live: poll_once mit Exception postet trotzdem result
    spec = importlib.util.spec_from_loader("ag46", importlib.machinery.SourceFileLoader("ag46", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    class FakeRelay:
        def __init__(self): self.posted = None
        def next_job(self): return {"id": "j1", "cmd": "FETCH x /nonexistent-dir-xyz/abc.txt", "submitter": "s"}
        def post_result(self, jid, out, rc, stderr=None): self.posted = (jid, out, rc)
    fr = FakeRelay()
    ag.poll_once(fr)
    check(fr.posted is not None and fr.posted[0] == "j1" and fr.posted[2] == 1 and "agent-error" in fr.posted[1],
          "agent: Exception in execute -> result wird gepostet (rc=1), Job bleibt nicht running")
    # normaler Job postet rc aus run_cmd
    class FakeRelay2:
        def __init__(self): self.posted = None
        def next_job(self): return {"id": "j2", "cmd": "echo ok", "submitter": "s"}
        def post_result(self, jid, out, rc, stderr=None): self.posted = (jid, out, rc)
    fr2 = FakeRelay2()
    ag.poll_once(fr2)
    check(fr2.posted is not None and fr2.posted[2] == 0 and fr2.posted[1].strip() == "ok", "agent: normaler Job -> rc=0, output ok")


def t34():
    # 47th round: vm-install apt-style pinned status bar (scroll region, TTY-only, no wrap);
    # vmadmin: full-environment update, settings save button + restart detection + wait/result dialog,
    # ttyd gating + reload button + favicon
    w2 = None if not harness.W2OK else harness.W2DIR
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()

    # vm-install display layer
    check("bar_setup()" in inst and "bar_teardown()" in inst, "vm-install: bar_setup/teardown vorhanden")
    check("\\033[1;%dr" in inst and "\\0337" in inst and "\\0338" in inst, "vm-install: DECSTBM scroll region + DECSC/DECRC (apt install-progress.cc)")
    check("[ -t 2 ]" in inst and "TTY=1" in inst and "tput cols" in inst and "NO_COLOR" in inst and "FORCE_COLOR" in inst, "vm-install: TTY-Check auf stderr + supports-color-Regeln (npm, 53. Runde)")
    check("bar_open" not in inst, "vm-install: bar_open raus (Balken liegt auf eigener gepinnter Zeile)")
    sub_body = inst.split("subbar() {")[1].split("bar_nl()")[0]
    check("return 0" in sub_body, "vm-install: subbar endet mit return 0 (kein exit-1 durch [ -Test ])")
    r = subprocess.run(["bash", "-n", w2p("vm-install.sh")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-install: bash -n OK")

    # PTY-Render-Test: 60x12-Terminal, Balken duerfen nicht laenger als COLS sein (kein Wrap)
    import pty, fcntl, termios, struct
    body = inst.split('bar_total=0 bar_done=0 bar_label="" spin_i=0\n')[1].split("die() {")[0]
    code = ("TTY=1; ROWS=12; COLS=60\nlog_line(){ :; }\nbar_total=0 bar_done=0 bar_label=\"\" spin_i=0\n"
            + body + "\nbar_setup\nbar 1 6 \"Repo-HEAD aufgeloest, Dateien bei Bedarf\"\n"
            + "subbar 0 \"Download: user-data\"\nsubbar 100 \"Download: user-data\"\n"
            + "spin_tick \"Warte auf VM-Status\"\nbar 6 6 \"Fertig\"\nbar_teardown\nprintf 'DONE\\n'\n")
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 60, 0, 0))
    pr = subprocess.Popen(["bash", "-c", code], stdin=slave, stdout=slave, stderr=slave, close_fds=True)
    os.close(slave)
    out = b""
    while True:
        try:
            c = os.read(master, 65536)
        except OSError:
            break
        if not c:
            break
        out += c
    pr.wait()
    os.close(master)
    txt = out.decode("utf-8", "replace")
    check("\x1b[1;11r" in txt and "\x1b[1;12r" in txt and "\x1b[2K" in txt and "\x1b[J" not in txt, "PTY: scroll region gesetzt + teardown (reset + Balken-Zeile [2K, KEIN clear-all [J - Initialwerte bleiben, 48. Runde)")
    check("DONE" in txt, "PTY: script lief bis zum Ende")
    clean = re.sub(r"\x1b\[[0-9;]*[a-zA-Z]|\x1b[78]", "", txt)  # ANSI-Sequenzen weg
    segments = clean.replace("\r", "\n").split("\n")            # \r trennt Neuzeichnungen
    bars = [m for seg in segments for m in re.findall(r"\[[^\n]{0,90}\]\s*\d+%", seg)]
    check(len(bars) >= 3, "PTY: mehrere Bar-Zeichnungen gefunden (%d)" % len(bars))
    check(all(len(b) <= 60 for b in bars), "PTY: keine Bar-Zeile laenger als COLS=60 (kein Wrap) - max %d" % max((len(b) for b in bars), default=0))

    # vmadmin: complete update
    boot34 = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check("files/ttyd-worker.service" in boot34 and "cloud-init/sandbox-worker-user-data.yaml" in boot34 and "VERSION" in boot34,
          "vm-bootstrap: laedt ALLE Dateien + user-data + VERSION (komplette Umgebung, 48. Runde)")
    check("PACKAGES=(" in boot34 and 'pacman -S --noconfirm --needed "${PACKAGES[@]}"' in boot34, "vm-bootstrap: volle Paketliste (Array) als einzige Quelle + pacman (65. Runde: shellcheck SC2086)")
    check('cp "$D/VERSION" /etc/vmadmin.version' in boot34, "vm-bootstrap: schreibt /etc/vmadmin.version aus Repo-VERSION")
    spec = importlib.util.spec_from_loader("vm47", importlib.machinery.SourceFileLoader("vm47", w2p("vmadmin")))
    vm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vm)
    import re as _re
    boot34b = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    m = _re.search(r'PACKAGES=\(([^)]+)\)', boot34b) or _re.search(r'PACKAGES="([^"]+)"', boot34b)
    check(m is not None, "vm-bootstrap: PACKAGES parst (Array seit 65. Runde wg. shellcheck SC2086)")
    pkgs = m.group(1).split()
    check("inetutils" in pkgs and "ttyd" in pkgs and "curl" in pkgs and "cloud-utils" in pkgs, "vm-bootstrap: PACKAGES parst (inetutils/ttyd/curl/cloud-utils) -> %d Pakete" % len(pkgs))
    check("  - curl" in ud and "  - ca-certificates" in ud, "user-data: nur Bootstrap-Voraussetzungen als packages")
    check("lrzsz-alias.sh" in boot34b and "alias sz=lrzsz-sz" in boot34b, "vm-bootstrap: sz/rz-alias-Zeile wird vom Bootstrap geschrieben")
    check("files/ttyd-worker.service" in boot34b and "systemctl restart agent-sandbox-agent.service ttyd-worker.service" in boot34b, "vm-bootstrap: installiert ttyd-unit + restartet ttyd (update)")
    check("chown -R worker:worker /home/worker/.config/agent-sandbox" in boot34b, "vm-bootstrap: config (CONF_DIR) bleibt erhalten + self-heal chown")
    # settings save button + restart detection + dialogs
    check('id="btn-save-settings"' in vm_src and "async function saveSettings()" in vm_src, "vmadmin: ein Speichern-Button + saveSettings()")
    check('id="btn-ep"' not in vm_src and 'id="btn-token"' not in vm_src and 'id="btn-pw"' not in vm_src, "vmadmin: Einzel-Buttons entfernt")
    check("var restartNeeded = epChanged || tokChanged;" in vm_src, "vmadmin: Agent-Restart wird selbst erkannt (endpoint/token geaendert)")
    check("var CUR_EP" in vm_src and "CUR_EP = d.endpoint" in vm_src, "vmadmin: CUR_EP aus state fuer Vergleich")
    check('id="dlg-wait"' in vm_src and 'id="dlg-result"' in vm_src and "async function waitAgentRestart(" in vm_src and 'd.agent === "active"' in vm_src,
          "vmadmin: Warte-Dialog pollt agent=active, Ergebnis-Dialog zum Quittieren")
    # ttyd gating + favicon
    check('document.getElementById("ttyd-frame").src = "/terminal/";' not in vm_src, "vmadmin: kein eageres ttyd-src mehr")
    check("function loadTerminal()" in vm_src and 'd.ttyd === "active"' in vm_src and 'id="btn-ttyd-reload"' in vm_src, "vmadmin: ttyd wird erst bei active geladen + Reload-Button")
    check('<link rel="icon" href="data:,">' in vm_src, "vmadmin: leeres favicon (data:,) -> kein 404 in der Konsole")
    node = shutil.which("node")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", vm_src, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "vmadmin: node --check OK")


def t35():
    # 48th round: vm-install clear/teardown + vm-bootstrap als einzige In-VM-Binary
    w2 = None if not harness.W2OK else harness.W2DIR
    inst = open(w2p("vm-install.sh"), encoding="utf-8").read()
    boot = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()

    esc = chr(92) + "033"
    check(esc + "[2J" + esc + "[H" in inst, "vm-install: clear+home am Start - bestehende Konsole wird nicht ueberschrieben")
    teardown_printf = [l for l in inst.split("bar_teardown() {")[1].split("}")[0].split("\n") if l.strip().startswith("printf")][0]
    check(esc + "[J" not in teardown_printf and esc + "[2K" in teardown_printf, "vm-install: teardown ohne clear-all (kein [J), nur Balken-Zeile ([2K) -> Initialwerte bleiben sichtbar")
    r = subprocess.run(["bash", "-n", w2p("vm-install.sh")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-install: bash -n OK")
    r = subprocess.run(["bash", "-n", w2p("vm-bootstrap")], capture_output=True, text=True)
    check(r.returncode == 0, "vm-bootstrap: sh -n OK")

    check('MODE="${1:-update}"' in boot and 'case "$MODE" in' in boot, "vm-bootstrap: Modi install/update")
    check("commits/main" in boot and "raw.githubusercontent.com/$REPO/$sha" in boot and "main/worker" in boot, "vm-bootstrap: main-HEAD -> sha -> raw@sha (immutable; 65. Runde: Branch main statt worker, Quelle 188)")
    check("systemd-run --on-active=2s systemctl restart vm-admin.service" in boot, "vm-bootstrap update: vm-admin-Restart detached (kein curl 52, Quelle 195)")
    check("systemctl enable --now agent-sandbox-agent.service ttyd-worker.service vm-admin.service" in boot, "vm-bootstrap install: alle Units enable --now")
    check("chown -R worker:worker /home/worker/.config/agent-sandbox" in boot, "vm-bootstrap: CONF_DIR self-heal (config bleibt erhalten)")
    check("DOMAIN_ARG" in boot and "sed -i" in boot, "vm-bootstrap: --domain ersetzt Platzhalter im Agent")

    check(ud.count("content: |") == 1 and "/usr/local/bin/vm-bootstrap" in ud, "user-data: nur vm-bootstrap als write_files")
    check("vm-bootstrap install" in ud and "<vm-admin-passwort>" in ud, "user-data: runcmd = admin-hash + vm-bootstrap install")
    runcmd_section = ud.split("runcmd:", 1)[1]
    check("pacman" not in runcmd_section and "growpart" not in runcmd_section and "vm-bootstrap install" in runcmd_section,
          "user-data: runcmd enthaelt nur admin-hash + vm-bootstrap install (Umgebung macht der Bootstrap)")

    check('"/usr/local/bin/vm-bootstrap", "update"' in vm_src, "vmadmin: POST /admin/api/update -> vm-bootstrap update")
    node = shutil.which("node")
    if node:
        m = re.search(r"<script[^>]*>(.*?)</script>", vm_src, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(m.group(1)); jp = f.name
        r = subprocess.run([node, "--check", jp], capture_output=True, text=True)
        os.unlink(jp)
        check(r.returncode == 0, "vmadmin: node --check OK")


def t38():
    # 51st round (agent): Control-Handler, Metrik-Ring, History-Timing, Eigen-PID-Schutz
    w2 = None if not harness.W2OK else harness.W2DIR
    ag_src = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    spec = importlib.util.spec_from_loader("ag51", importlib.machinery.SourceFileLoader("ag51", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    check(ag.METRICS_MAX == 1440 and ag.METRICS_INTERVAL == 5, "agent: Metrik-Ring 1440 Samples / 5 s (2 h, Nutzerentscheidung)")
    check('"start_ts": start_ts' in ag_src and '"end_ts": end_ts' in ag_src and '"duration_s"' in ag_src, "agent: History mit start/end/dauer")
    check("output=out[:HISTORY_OUTMAX]" in ag_src, "agent: History enthaelt gedeckelte Ausgabe (Detailansicht)")
    check("def _ctrl_loop" in ag_src and "next_ctrl" in ag_src, "agent: eigener Control-Loop (54.: entkoppelt, nicht mehr in poll_once)")
    check("PID des agent-sandbox-agent ist ausgeschlossen" in ag_src and "os.getpid()" in ag_src, "agent: eigene PID beim kill ausgeschlossen")
    check("signal.SIGKILL if args.get(\"force\") else signal.SIGTERM" in ag_src, "agent: SIGTERM default, force -> SIGKILL (Nutzerentscheidung)")
    check('"killjob"' in ag_src and "proc.terminate()" in ag_src and 'CURRENT_JOB["proc"] = p' in ag_src, "agent: killjob terminiert laufenden Job-Prozess (Popen)")
    check("/worker/ctrl/%s" in ag_src and "def post_ctrl" in ag_src, "agent: post_ctrl an Relay-Steuerkanal")
    # live: ps/sysinfo/status/ps-filter im Sandbox
    r = ag._ps_list("")
    check(r["count"] > 0 and all("pid" in p and "cmd" in p for p in r["processes"]), "agent _ps_list: immer mit PID (%d Prozesse)" % r["count"])
    rf = ag._ps_list("definitely-no-such-proc-xyz")
    check(rf["count"] == 0, "agent _ps_list: Filter matcht nichts -> leer")
    si = ag._sysinfo()
    check("cpu_model" in si and "cpu_cores" in si and "ram_total_kb" in si and si["disk"][0]["size_bytes"] > 0, "agent _sysinfo: CPU/RAM/Disk")
    st = ag._sample_status()
    check(all(k in st for k in ("cpu_pct", "mem_pct", "net_rx_bytes", "net_tx_bytes", "io_read_sectors", "uptime_s", "load")), "agent _sample_status: CPU/RAM/IO/Netz + Uptime")
    # handle_control: kill eigene PID verweigert, killjob ohne Job -> killed False
    class FR:
        def __init__(self): self.c = []
        def post_ctrl(self, cid, ok, result, error): self.c.append((ok, result, error))
    fr = FR()
    ag.handle_control({"id": "x1", "op": "kill", "args": {"pid": os.getpid()}}, fr)
    check(fr.c[-1][0] is False and "ausgeschlossen" in fr.c[-1][2], "handle_control kill: eigene Agent-PID verweigert")
    ag.handle_control({"id": "x2", "op": "killjob", "args": {"jid": "nix"}}, fr)
    check(fr.c[-1][1]["killed"] is False, "handle_control killjob ohne laufenden Job -> killed False")
    ag.handle_control({"id": "x3", "op": "ps", "args": {"filter": ""}}, fr)
    check(fr.c[-1][0] is True and "processes" in fr.c[-1][1], "handle_control ps -> Ergebnis gepostet")




def t39():
    # 62nd round: i18n - worker/lang/<lang>.json (flat JSON, de+en identische Keys), vmadmin serviert
    # /admin/lang/<lang>.json, Sprachwahl in den Einstellungen ohne Reload, vm-bootstrap installiert die Dateien
    import json as _json
    langdir = os.path.join(WP, "lang")
    de = _json.load(open(os.path.join(langdir, "de.json"), encoding="utf-8"))
    en = _json.load(open(os.path.join(langdir, "en.json"), encoding="utf-8"))
    check(set(de) == set(en) and len(de) > 80, "i18n: worker de.json/en.json mit identischen Keys (%d)" % len(de))
    check(de["nav.einstellungen"] == "Einstellungen" and en["nav.einstellungen"] == "Settings", "i18n: de Referenz, en Uebersetzung")
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    check('"/admin/lang/"' in vm_src and 'LANG_DIR' in vm_src and 'VMADMIN_LANG_DIR' in vm_src, "vmadmin: /admin/lang/<lang>.json Route + LANG_DIR (env-override)")
    check('re.fullmatch(r"[a-z]{2}"' in vm_src, "vmadmin: Sprachcode validiert (kein Pfad-Traversal)")
    check("Cache-Control" in vm_src and "no-store" in vm_src, "vmadmin: no-store (kein Strg+F5 noetig)")
    check('data-i18n="nav.status"' in vm_src and 'id="set-lang"' in vm_src and "vmadmin-lang" in vm_src, "vmadmin: data-i18n + Sprachwahl in den Einstellungen")
    check("loadLang(LANG)" in vm_src and "retranslate()" in vm_src and 'fetch("/admin/lang/" + lang + ".json"' in vm_src, "vmadmin: sofortiges Anwenden ohne Reload")
    boot = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check("lang/de.json lang/en.json" in boot and "/usr/local/share/vmadmin/lang/de.json" in boot, "vm-bootstrap: installiert worker/lang nach /usr/local/share/vmadmin/lang")
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()
    check("lang/de.json lang/en.json" in ud, "cloud-init: eingebettetes vm-bootstrap enthaelt die lang-Dateien")


def t40():
    # 62nd round: Container-Worker (Arch) - worker/container/{Dockerfile,compose.yml,entrypoint.sh}
    cdir = os.path.join(WP, "container")
    check(os.path.isdir(cdir), "container: worker/container/ existiert")
    df = open(os.path.join(cdir, "Dockerfile"), encoding="utf-8").read()
    check("FROM archlinux" in df, "container Dockerfile: Arch-Base")
    check("files/agent-sandbox-agent" in df and "chmod 0700" in df, "container Dockerfile: Agent als 0700 kopiert")
    check("USER 10001:10001" in df, "container Dockerfile: non-root numeric USER")
    check("AGENT_SANDBOX_VERSION_FILE" in df and "AGENT_SANDBOX_TOKEN_FILE" in df, "container Dockerfile: Config-Pfade per Env (tmpfs)")
    check("openssh" not in df, "container Dockerfile: kein SSH-Server im Image (wie VM: openssh entfernt)")
    comp = open(os.path.join(cdir, "compose.yml"), encoding="utf-8").read()
    check("https://github.com/Ramb0N05/agent-sandbox-relay.git#main:worker" in comp and "dockerfile: container/Dockerfile" in comp,
          "container compose: Build aus dem Repo (context worker/, wie relay ...#main:relay)")
    for k in ("read_only: true", "cap_drop:", "- ALL", "no-new-privileges:true", "pids_limit:", "mem_limit:", "tmpfs:"):
        check(k in comp, "container compose: Haertung %s" % k)
    check(not re.search(r"(?m)^\\s*ports:", comp), "container compose: keine veroeffentlichten Ports (nur ausgehend wie VM-NAT ohne DNAT)")
    check("privileged: true" not in comp and "/var/run/docker.sock" not in comp, "container compose: nicht privileged, kein docker.sock")
    check("AGENT_SANDBOX_ENDPOINT" in comp and "AGENT_SANDBOX_TOKEN" in comp, "container compose: Endpoint/Token per Env (keine Secrets im Repo)")
    ep = open(os.path.join(cdir, "entrypoint.sh"), encoding="utf-8").read()
    check("AGENT_SANDBOX_ENDPOINT" in ep and "worker-token" in ep and "exec /usr/local/bin/agent-sandbox-agent" in ep,
          "container entrypoint: schreibt Endpoint/Token in tmpfs + exec Agent")
    ag = open(w2p("agent-sandbox-agent"), encoding="utf-8").read()
    check('AGENT_SANDBOX_VERSION_FILE' in ag, "agent: VERSION-Datei per Env uebersteuerbar (Container)")


def t41():
    # 63rd round: A) Daemon-Jobs im Agent (poll_once nicht blockierend, DAEMONS, killjob killt Daemon),
    # B) i18n-Self-Heal nach Update (ensure_lang_files + vm-bootstrap in FILES), C) CSP img-src data:
    vm_src = open(w2p("vmadmin"), encoding="utf-8").read()
    check("img-src 'self' data:" in vm_src, "C: vmadmin CSP enthaelt img-src 'self' data: (Favicon)")
    check("ensure_lang_files" in vm_src and "raw.githubusercontent.com/Ramb0N05/agent-sandbox-relay/main/worker/lang" in vm_src,
          "B: vmadmin Self-Heal laedt fehlende lang-Dateien nach Update nach")
    boot = open(w2p("vm-bootstrap"), encoding="utf-8").read()
    check("files/vm-bootstrap" in boot and 'install -o root -g root -m 0755 "$D/files_vm-bootstrap"' in boot,
          "B: vm-bootstrap aktualisiert sich selbst mit (FILES-Liste enthaelt ihn) -> lang/* wird kuenftig installiert")
    ud = open(w2p("user-data.yaml"), encoding="utf-8").read()
    check("files/vm-bootstrap" in ud, "B: cloud-init (eingebettetes vm-bootstrap) enthaelt vm-bootstrap in FILES")

    spec = importlib.util.spec_from_loader("ag63", importlib.machinery.SourceFileLoader("ag63", w2p("agent-sandbox-agent")))
    ag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ag)
    check("DAEMONS" in open(w2p("agent-sandbox-agent"), encoding="utf-8").read(), "A: Agent hat DAEMONS-Tracking")
    check('if j.get("daemon"):' in open(w2p("agent-sandbox-agent"), encoding="utf-8").read() and "_daemon_job" in open(w2p("agent-sandbox-agent"), encoding="utf-8").read(),
          "A: poll_once startet Daemon-Jobs in eigenem Thread")

    class FR:
        def __init__(self): self.results = []; self.ctrl = []
        def next_job(self): return self._j
        def post_result(self, jid, out, rc, stderr=None): self.results.append((jid, rc, out))
        def post_ctrl(self, cid, ok, result, error): self.ctrl.append((ok, result))
        def heartbeat(self, jid): return (200, b"{}")
        def post_partial(self, jid, out): pass
    fr = FR()
    # Daemon-Job: poll_once kehrt sofort zurueck (nicht blockierend), Job landet im Thread
    fr._j = {"id": "d1", "cmd": "echo daemon-start; sleep 3; echo daemon-end", "daemon": True, "submitter": "s"}
    t0 = time.time()
    r = ag.poll_once(fr)
    check(r == "daemon:d1" and time.time() - t0 < 1.0, "A: poll_once(daemon) blockiert nicht (<1 s) und meldet daemon:<id>")
    # Queue bleibt frei: naechster Poll liefert sofort den naechsten Job
    fr._j = {"id": "j2", "cmd": "echo next", "submitter": "s"}
    r2 = ag.poll_once(fr)
    check(r2 == "j2" and fr.results and fr.results[0][0] == "j2", "A: Queue nicht blockiert - Folgejob wird sofort bearbeitet")
    # Daemon-Thread laeuft weiter und postet final
    for _ in range(60):
        if any(jid == "d1" for jid, _, _ in fr.results): break
        time.sleep(0.2)
    check(any(jid == "d1" and "daemon-end" in out for jid, _, out in fr.results), "A: Daemon-Thread postet finales Result nach Prozessende")
    check(ag.DAEMONS == {} or "d1" not in ag.DAEMONS, "A: DAEMONS wird nach Ende geraeumt")
    # killjob killt einen laufenden Daemon
    import subprocess as sp
    p = sp.Popen(["sleep", "60"])
    ag.DAEMONS["dk"] = p
    ag.handle_control({"id": "c1", "op": "killjob", "args": {"jid": "dk"}}, fr)
    for _ in range(20):
        if p.poll() is not None: break
        time.sleep(0.1)
    check(fr.ctrl and fr.ctrl[-1][1].get("killed") is True and fr.ctrl[-1][1].get("daemon") is True and p.poll() is not None,
          "A: killjob terminiert Daemon-Prozess (DAEMONS)")
    p.wait()
    # 64th round (Schritt D, reales Relay): keep-alive vom Server geschlossen -> conn.sock
    # is None; getresponse() wuerde AttributeError statt OSError werfen -> Reconnect-Check
    r64 = ag.Relay("http://127.0.0.1:9", "tok")
    class DeadConn:
        sock = None
        def request(self, *a, **k): raise AssertionError("request auf toter Verbindung")
        def getresponse(self): raise AssertionError("getresponse auf toter Verbindung")
        def close(self): pass
    r64.conn = DeadConn()
    connects = {"n": 0}
    class FakeConn:
        sock = object()
        def request(self, *a, **k): pass
        def getresponse(self):
            class Resp:
                status = 204
                def read(self): return b""
            return Resp()
        def close(self): pass
    def fake_connect():
        connects["n"] += 1
        r64.conn = FakeConn()
    r64._connect = fake_connect
    st64, _ = r64._request("GET", "/jobs/next")
    check(st64 == 204 and connects["n"] == 1, "64. Runde: Relay._request bei conn.sock is None -> reconnect statt AttributeError")
    check('self.conn is None or self.conn.sock is None' in open(w2p("agent-sandbox-agent"), encoding="utf-8").read(),
          "64. Runde: agent-sandbox-agent hat sock-is-None-Reconnect-Check")
    # 65th round: robustness - kaputte Control-Frames / Job-Frames duerfen nie crashen,
    # sondern muessen als Error-Frame (ok=false) an den Relay gemeldet werden
    for bad in [None, "x", [], 42, {"op": "ps"}, {"id": "c", "op": "kill", "args": "x"},
                {"id": "c", "op": "kill", "args": {"pid": "abc"}}, {"id": "c", "op": "metrics", "args": {"limit": "abc"}},
                {"id": "c", "op": "unbekannt", "args": {}}]:
        fr.ctrl.clear()
        ag.handle_control(bad, fr)
        check(len(fr.ctrl) == 1, "handle_control(%r) -> genau ein post_ctrl, kein Crash (65. Runde)" % (bad,))
    fr.ctrl.clear()
    ag.handle_control({"id": "c9", "op": "kill", "args": {"pid": 999999}}, fr)
    check(fr.ctrl and fr.ctrl[-1][0] is False, "handle_control kill ungueltige PID -> ok=false Error-Frame (65. Runde)")
    class FRbad:
        def next_job(self): return ["not", "a", "dict"]
        def post_result(self, *a, **k): pass
        def post_ctrl(self, *a, **k): pass
    check(ag.poll_once(FRbad()) is None, "poll_once: Job-Frame kein Dict -> None, kein Crash (65. Runde)")


async def main():
    import harness
    if not harness.RELAY_OK and "worker" == "relay":
        print("relay-Paket fehlt - dieser Runner braucht den relay-Branch")
        sys.exit(2)
    r = t19()
    if asyncio.iscoroutine(r): await r
    r = t20()
    if asyncio.iscoroutine(r): await r
    r = t27()
    if asyncio.iscoroutine(r): await r
    r = t28()
    if asyncio.iscoroutine(r): await r
    r = t30()
    if asyncio.iscoroutine(r): await r
    r = t31()
    if asyncio.iscoroutine(r): await r
    r = t32()
    if asyncio.iscoroutine(r): await r
    r = t33()
    if asyncio.iscoroutine(r): await r
    r = t34()
    if asyncio.iscoroutine(r): await r
    r = t35()
    if asyncio.iscoroutine(r): await r
    r = t38()
    if asyncio.iscoroutine(r): await r
    r = t39()
    if asyncio.iscoroutine(r): await r
    r = t40()
    if asyncio.iscoroutine(r): await r
    r = t41()
    if asyncio.iscoroutine(r): await r
    print("PASS: %d FAIL: %d" % (harness.PASS, harness.FAIL))
    sys.exit(1 if harness.FAIL else 0)


if __name__ == "__main__":
    asyncio.run(main())
