import argparse
from contextlib import contextmanager
import ftplib
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import sys
import tempfile
import time

import paho.mqtt.client as mqtt

from slice import slice_model

CONFIG = Path.home() / ".config/a1"
TOKEN = CONFIG / "access-code"
CERT = CONFIG / "printer.pem"
HOST = os.environ.get("A1_HOST", "192.168.1.215")
PROFILE = "A1 | 0.4 mm nozzle | 0.20 mm layers | Generic PLA | textured PEI | no supports"


def tls():
    ctx = ssl.create_default_context(cafile=str(CERT))
    # Trust only the saved printer certificate; its CN is the serial, not the IP.
    ctx.check_hostname = False
    ctx.verify_flags = ssl.VERIFY_X509_PARTIAL_CHAIN
    return ctx


class PrinterFTP(ftplib.FTP_TLS):
    def connect_tls(self):
        self.connect(HOST, 990, timeout=20)

    def getresp(self):
        if not isinstance(self.sock, ssl.SSLSocket):
            self.file.close()
            self.sock = self.context.wrap_socket(self.sock)
            self.file = self.sock.makefile("r", encoding=self.encoding)
        return super().getresp()

    def ntransfercmd(self, cmd, rest=None):
        data, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(data, session=self.sock.session), size


@contextmanager
def storage(code):
    ftp = PrinterFTP(context=tls())
    try:
        ftp.connect_tls()
        ftp.login("bblp", code)
        ftp.prot_p()
        ftp.voidcmd("TYPE I")
        yield ftp
    finally:
        ftp.close()


def files(ftp, folder="/"):
    with ftp.transfercmd("LIST " + folder) as data, data.makefile("rb") as stream:
        lines = stream.read().decode().splitlines()
    ftp.voidresp()
    result = {}
    for line in lines:
        fields = line.split(None, 8)
        if len(fields) != 9:
            raise ValueError("Unexpected printer directory format.")
        if fields[0].startswith("-"):
            result[fields[8]] = int(fields[4])
    return result


def available_name(stem, existing):
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_-")[:60] or "Model"
    used = {n.casefold() for n in existing}
    name = base + ".gcode.3mf"
    i = 2
    while name.casefold() in used:
        name = f"{base}_{i}.gcode.3mf"
        i += 1
    return name


def require_idle(code):
    if status(code)["gcode_state"] not in ("IDLE", "FINISH"):
        raise ValueError("Wait until the printer is idle.")


def remove_jobs(code, names):
    names = list(dict.fromkeys(names))
    for name in names:
        if (not name.lower().endswith(".gcode.3mf") or
                any(c in name for c in "/\\\r\n\0") or not name.isprintable()):
            raise ValueError("Only root-level .gcode.3mf uploads can be removed.")
    with storage(code) as ftp:
        before = files(ftp)
    for name in names:
        if name not in before:
            raise ValueError(f"File not found: {name}. Check a1 list.")
        print(f"  {name} ({before[name] / 1e6:.2f} MB)")
    confirm(f"Permanently delete these {len(names)} file(s) from the SD card?")
    require_idle(code)
    with storage(code) as ftp:
        current = files(ftp)
        if any(current.get(n) != before[n] for n in names):
            raise ValueError("File list changed. Check a1 list and try again.")
        for name in names:
            ftp.delete("/" + name)
            print("Removed:", name)
        if set(names).intersection(files(ftp)):
            raise ValueError("Could not verify removal. Check a1 list.")


def rename_job(code, old, new):
    suffix = ".gcode.3mf"
    if not new.lower().endswith(suffix):
        new += suffix
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,69}", new[:-len(suffix)]):
        raise ValueError("Use a short name with letters, numbers, underscores, dots or hyphens.")
    require_idle(code)
    with storage(code) as ftp:
        before = files(ftp)
        if old not in before or not old.lower().endswith(suffix):
            raise ValueError("Choose an existing .gcode.3mf file from a1 list.")
        if new.casefold() in {n.casefold() for n in before}:
            raise ValueError("That filename already exists.")
        ftp.rename("/" + old, "/" + new)
        after = files(ftp)
        if old in after or after.get(new) != before[old]:
            raise ValueError("Could not verify rename. Check a1 list.")
        print(f"{old} -> {new}")


def upload(job, stem, code):
    size = job.stat().st_size
    with storage(code) as ftp:
        name = available_name(stem, files(ftp))
        print(f"Uploading {name} ({size / 1e6:.2f} MB)...", flush=True)
        with job.open("rb") as src, ftp.transfercmd("STOR /" + name) as data:
            sent = 0
            last = time.monotonic()
            while chunk := src.read(65536):
                data.sendall(chunk)
                sent += len(chunk)
                if time.monotonic() - last >= 1:
                    print(f"Sent {sent * 100 // size}%", flush=True)
                    last = time.monotonic()
            # The A1 waits for TCP EOF. unwrap() waits for a reciprocal
            # TLS close_notify and can deadlock before the FTP 226 reply.
        print("File sent. Checking the size on the printer...", flush=True)
        ftp.voidresp()
        if ftp.size("/" + name) != size:
            raise ValueError("Upload size mismatch.")
        print("Uploaded:", name)
        return name


def request(code, command="pushall", **fields):
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set("bblp", code)
    client.tls_set_context(tls())
    client.tls_insecure_set(True)  # skip DNS matching only; certificate remains pinned
    seq = str(secrets.randbelow(900000) + 10000)
    answers = []
    group = "pushing" if command == "pushall" else "print"

    def connected(c, userdata, flags, reason, props):
        if reason.is_failure:
            raise ValueError(f"MQTT login failed ({reason}). Check LAN mode and access code.")
        subject = c.socket().getpeercert()["subject"]
        serial = next(v for row in subject for k, v in row if k == "commonName")
        c.subscribe(f"device/{serial}/report")
        payload = {group: dict(sequence_id=seq, command=command, **fields)}
        c.publish(f"device/{serial}/request", json.dumps(payload))

    def message(c, userdata, msg):
        report = json.loads(msg.payload).get("print", {})
        if command == "pushall" and "gcode_state" in report:
            answers.append(report)
        elif report.get("command") == command and str(report.get("sequence_id")) == seq:
            answers.append(report)

    client.on_connect = connected
    client.on_message = message
    client.connect_timeout = 6
    client.connect(HOST, 8883)
    try:
        deadline = time.monotonic() + 15
        while not answers and time.monotonic() < deadline:
            if client.loop(timeout=1) != mqtt.MQTT_ERR_SUCCESS:
                raise ValueError("Printer disconnected. Check LAN access and firmware settings.")
        if not answers:
            raise ValueError("No acknowledgement. Check the printer before retrying.")
        answer = answers[0]
        if str(answer.get("result", "")).lower() in ("fail", "failed", "error"):
            raise ValueError(f"Printer rejected {command}: {answer.get('reason', 'unknown')}")
        return answer
    finally:
        client.disconnect()


def status(code):
    data = request(code)
    print(f"{HOST}: {data['gcode_state']} | {data.get('subtask_name','')} "
          f"{data.get('mc_percent','?')}% | nozzle {data.get('nozzle_temper','?')}°C "
          f"| bed {data.get('bed_temper','?')}°C")
    return data


def slots(data):
    ams = data.get("ams", {})
    unit = next((u for u in ams.get("ams", []) if str(u.get("id")) == "0"), None)
    if not unit:
        raise ValueError("No AMS Lite reported. Check the printer connection.")
    bits = int(str(ams.get("tray_exist_bits", "0")), 16)
    trays = {int(t["id"]): t for t in unit.get("tray", [])}
    return {i + 1: trays.get(i, {}) if bits & (1 << i) else None for i in range(4)}


def terminal_color_mode():
    if not sys.stdout.isatty() or os.getenv("NO_COLOR") or os.getenv("TERM") == "dumb":
        return 0
    if os.getenv("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return 24
    if "256color" in os.getenv("TERM", ""):
        return 8
    import curses
    try:
        curses.setupterm()
        colors = curses.tigetnum("colors")
    except curses.error:
        return 0
    return 24 if colors >= 2**24 else 8 if colors >= 256 else 0


def color_hex(value, mode):
    text = "#" + value
    if not mode:
        return text
    rgb = bytes.fromhex(value)
    if mode == 24:
        bg = "2;" + ";".join(map(str, rgb))
    else:
        # xterm palette: 6x6x6 cube plus 24 grays. Skip theme-dependent 0-15.
        levels = (0, 95, 135, 175, 215, 255)
        palette = [(r, g, b) for r in levels for g in levels for b in levels]
        palette.extend((v, v, v) for v in range(8, 239, 10))
        def distance(c):
            return sum((a - b)**2 for a, b in zip(c, rgb))
        index = min(range(len(palette)), key=lambda i: distance(palette[i]))
        bg = f"5;{index + 16}"
        rgb = palette[index]
    # Pick black or white for the higher contrast against the displayed color.
    def linear(x):
        x /= 255
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055)**2.4
    luminance = sum(w * linear(v) for w, v in zip((0.2126, 0.7152, 0.0722), rgb))
    fg = 16 if luminance > 0.179 else 231
    return f"\033[38;5;{fg};48;{bg}m {text} \033[0m"


def describe(tray, mode=0):
    if tray is None:
        return "empty"
    color = (tray.get("tray_color") or "")[:6]
    return f"{tray.get('tray_type') or 'unknown material'} " + (
        color_hex(color, mode) if re.fullmatch("[0-9a-fA-F]{6}", color) else "unknown color")


def filament(data, slot):
    if slot is None:
        return "external spool", {"use_ams": False}
    tray = slots(data)[slot]
    label = f"AMS Lite slot {slot}: {describe(tray)}"
    if not tray or tray.get("tray_type") != "PLA":
        raise ValueError(f"{label}. Select a loaded PLA slot for this profile.")
    # Single-filament job: map its first filament to the zero-based AMS tray.
    return label, {"use_ams": True, "ams_mapping": [slot - 1]}


def idle(code, slot):
    data = status(code)
    if data["gcode_state"] not in ("IDLE", "FINISH") or data.get("print_error", 0):
        raise ValueError("Printer busy or reporting an error.")
    if "nozzle_diameter" in data and float(data["nozzle_diameter"]) != 0.4:
        raise ValueError("Printer needs a 0.4 mm nozzle for this profile.")
    return filament(data, slot)


def start_job(code, name, slot, source, mapping):
    if idle(code, slot) != (source, mapping):
        raise ValueError("Slot information changed. Print not started.")
    print("Requesting print start...", flush=True)
    result = request(code, "project_file", param="Metadata/plate_1.gcode",
                     url="file:///sdcard/" + name, subtask_name=name[:-10],
                     project_id="0", profile_id="0", task_id="0", subtask_id="0",
                     file=name, md5="", timelapse=False, bed_type="textured_plate",
                     bed_leveling=True, flow_cali=True, vibration_cali=False,
                     layer_inspect=False, **mapping)
    print("Print response:", result.get("result", "received"))


def confirm(prompt):
    if input(prompt + " [y/N] ").strip().lower() not in ("y", "yes"):
        sys.exit("Cancelled.")


def main():
    parser = argparse.ArgumentParser(description=PROFILE, epilog="Set A1_HOST to override the printer IP.")
    subs = parser.add_subparsers(dest="action", required=True)
    for name, helptext in [
        ("setup", "verify and save LAN access code locally (mode 600)"),
        ("status", "show current job and temperatures"),
        ("slots", "list AMS Lite slots with reported material and RGB color"),
        ("list", "list SD card uploads and bundled models"),
        ("rm", "remove one or more root-level uploads after confirmation"),
        ("rename", "rename a sliced job on the SD card without overwriting"),
        ("pause", "pause printing"), ("resume", "resume printing"),
        ("cancel", "stop the current print"), ("slice", "slice an STL offline"),
        ("upload", "slice STL and copy to printer without starting"),
        ("start", "print an existing A1 upload from the SD card without slicing or uploading"),
        ("print", "slice STL, upload and start after confirmation")
    ]:
        sub = subs.add_parser(name, help=helptext)
        if name == "rm":
            sub.add_argument("names", nargs="+", help="exact upload filenames from a1 list")
        if name == "rename":
            sub.add_argument("old", help="exact filename of a root-level upload")
            sub.add_argument("new", help="new name (.gcode.3mf added automatically)")
        if name in ("slice", "upload", "print"):
            sub.add_argument("model", type=Path, help="STL in mm, already oriented for printing")
        if name == "slice":
            sub.add_argument("-o", "--output", type=Path)
        if name == "start":
            sub.add_argument("job", help="exact root-level .gcode.3mf name from a1 list")
        if name in ("print", "start"):
            sub.add_argument("--slot", type=int, choices=range(1, 5),
                             help="physical AMS Lite slot (default: external spool)")
    args = parser.parse_args()
    action = args.action
    if action == "slice":
        dest = args.output or args.model.with_suffix(".gcode.3mf")
        print(PROFILE)
        slice_model(args.model, dest)
        print(dest)
        return
    if action == "setup":
        code = getpass.getpass("Printer LAN access code (hidden): ").strip()
        if not code:
            sys.exit("No code entered.")
        status(code)
        with tempfile.NamedTemporaryFile(dir=CONFIG, delete=False, mode="w") as f:
            f.write(code)
        os.replace(f.name, TOKEN)
        print("Saved to", TOKEN)
        return
    if not TOKEN.exists():
        sys.exit("Run a1 setup first. Use the LAN access code shown on the printer.")
    code = TOKEN.read_text().strip()
    if action == "status":
        status(code)
    elif action == "list":
        with storage(code) as ftp:
            for name, size in files(ftp).items():
                print(f"{name}\t{size / 1e6:.2f} MB")
            try:
                models = files(ftp, "/model")
            except ftplib.error_perm as exc:
                if not str(exc).startswith("550"):
                    raise
                print("No accessible /model folder.", file=sys.stderr)
            else:
                for name, size in models.items():
                    print(f"model/{name}\t{size / 1e6:.2f} MB")
    elif action == "rm":
        remove_jobs(code, args.names)
    elif action == "rename":
        rename_job(code, args.old, args.new)
    elif action == "slots":
        mode = terminal_color_mode()
        for number, tray in slots(request(code)).items():
            print(f"Slot {number}: {describe(tray, mode)}")
    elif action == "start":
        name = args.job
        if not re.fullmatch(r"[A-Za-z0-9_.-]+\.gcode\.3mf", name):
            raise ValueError("Choose a root-level .gcode.3mf upload from a1 list.")
        source, mapping = idle(code, args.slot)
        with storage(code) as ftp:
            size = files(ftp).get(name)
        if not size:
            raise ValueError("Saved file missing or empty. Check a1 list.")
        print(f"Saved job: {name} ({size / 1e6:.2f} MB). Using its existing slice settings.")
        confirm(f"Clear plate and trusted A1 0.4 mm PLA job for textured PEI? Start using {source}?")
        with storage(code) as ftp:
            if files(ftp).get(name) != size:
                raise ValueError("Saved file changed. Print not started.")
        start_job(code, name, args.slot, source, mapping)
    elif action in ("print", "upload"):
        print(PROFILE)
        with tempfile.TemporaryDirectory() as folder:
            job = Path(folder) / "job.gcode.3mf"
            slice_model(args.model, job)
            if action == "print":
                source, mapping = idle(code, args.slot)
                print("Filament:", source)
                confirm(f"Clear plate, correct nozzle and PLA loaded? Print {args.model.name} using {source}?")
            try:
                name = upload(job, args.model.stem, code)
            except TimeoutError as exc:
                raise ValueError("Upload timed out. No print command sent. Check a1 list.") from exc
            if action == "print":
                start_job(code, name, args.slot, source, mapping)
    else:
        status(code)
        if action != "pause":
            confirm(f"{action.capitalize()} the current print?")
        result = request(code, "stop" if action == "cancel" else action, param="")
        print("Response:", result.get("result", "received"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, EOFError, ftplib.Error, RuntimeError) as exc:
        sys.exit(f"a1: {exc}")
    except KeyboardInterrupt:
        sys.exit("Interrupted. Check printer status before retrying.")
