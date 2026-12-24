"""Fallback for the cloud links bot while the GitHub secrets are not set.

GET shows what would be sent. POST runs one normal check. The caller cannot pass links or text:
the bot itself finds the brands' own on-time posts and skips everything already in Slack.
"""
import argparse
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import links_bot  # noqa: E402


class handler(BaseHTTPRequestHandler):
    def respond(self, dry_run):
        links_bot.CACHE.clear()
        links_bot.LINES.clear()
        status = 200
        try:
            links_bot.run(argparse.Namespace(dry_run=dry_run, alert="alert=1" in self.path, skip=["x"]))
        except Exception as error:
            status = 500
            links_bot.log(f"Stopped: {type(error).__name__}")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("\n".join(links_bot.LINES).encode())

    def do_GET(self):
        self.respond(True)

    def do_POST(self):
        self.respond(False)
