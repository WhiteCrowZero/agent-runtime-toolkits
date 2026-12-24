"""Build the standalone viewer using only files in this directory."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Insert parent files first so their nested placeholders can be resolved.
SOURCES = {
    "STYLE": "src/style.css",
    "DATA": "src/data.js",
    "APP": "src/app.js",
    "MEDIA": "src/media.js",
    "DETAIL": "src/detail.js",
    "LIFECYCLE": "src/lifecycle.js",
    "DEMO": "src/demo.js",
    "CHART": "vendor/echarts.min.js",
}


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def build():
    doc = read("src/index.html")
    for key, path in SOURCES.items():
        marker = f"/*{key}*/"
        if doc.count(marker) != 1:
            raise ValueError(f"Expected one placeholder for {path}")
        doc = doc.replace(marker, read(path).replace("</script", r"<\/script"))
    notice = read("vendor/LICENSE") + "\n" + read("vendor/NOTICE")
    doc = doc.replace("<!--NOTICE-->", "<!--\n" + notice.replace("--", "- -") + "\n-->")
    (ROOT / "RuntimeViewer.html").write_text(doc, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    build()
