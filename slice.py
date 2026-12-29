from pathlib import Path
import subprocess
import zipfile
import tempfile
import shutil

ROOT = Path(__file__).resolve().parent


def slice_model(source, dest):
    if source.suffix.lower() != ".stl" or not source.is_file():
        raise ValueError("Supply an existing STL in millimeters.")
    if dest.exists():
        raise ValueError(f"{dest} already exists. Choose another output with -o.")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        result = subprocess.run([
            ROOT / "squashfs-root/AppRun", "--load-settings",
            f"{ROOT}/machine.json;{ROOT}/process.json", "--load-filaments",
            ROOT / "filament.json", "--arrange", "1", "--orient", "0",
            "--strict", "--slice", "0", "--outputdir", tmp,
            "--export-3mf", "job.gcode.3mf", source.resolve()
        ], cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        job = tmp / "job.gcode.3mf"
        if result.returncode or not job.exists():
            raise ValueError("Slicing failed:\n" + result.stdout[-1800:])
        with zipfile.ZipFile(job) as z:
            if [s for s in z.namelist() if s.endswith(".gcode")] != ["Metadata/plate_1.gcode"]:
                raise ValueError("Expected exactly one sliced plate.")
            with z.open("Metadata/plate_1.gcode") as stream:
                for line in stream:
                    if not line.startswith(b";"):
                        break
                    if b"printing time" in line or b"filament used [g]" in line:
                        print(line.decode().strip("; \n"))
        with dest.open("xb") as out, job.open("rb") as src:
            shutil.copyfileobj(src, out)
