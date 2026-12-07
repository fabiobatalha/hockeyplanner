"""Build localized HTML email layouts with inline illustrations."""

from html import escape
from pathlib import Path

ART = Path(__file__).resolve().parents[2] / "web"


def illustrated_email(language, subject, paragraphs, link, link_label, *, artwork, alt):
    cid = f"{artwork}@hockeyplanner"
    content = "".join(f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs)
    html = (
        f'\n    <html lang="{escape(language)}"><body style="margin:0;padding:24px 12px;'
        'background:#edf2f8;color:#152741;font-family:Arial,sans-serif">\n'
        '    <div style="max-width:600px;margin:0 auto;background:#fff;'
        'border:1px solid #dce5f0;border-radius:12px;overflow:hidden">\n'
        f'      <img src="cid:{cid}" width="600" alt="{escape(alt)}" '
        'style="display:block;width:100%;height:auto;border:0">\n'
        '      <div style="padding:24px;line-height:1.55">\n'
        f'        <h1 style="margin:0 0 16px;font-size:22px">{escape(subject)}</h1>\n'
        f"        {content}\n"
        f'        <p style="margin:22px 0 0"><a href="{escape(link)}" style="display:inline-block;'
        "padding:10px 16px;background:#174fc9;color:#fff;border-radius:6px;"
        f'text-decoration:none;font-weight:bold">{escape(link_label)}</a></p>\n'
        "      </div>\n"
        "    </div></body></html>\n"
        "    "
    )
    return {"html": html, "inline_jpeg": (cid, (ART / f"{artwork}.jpg").read_bytes())}
