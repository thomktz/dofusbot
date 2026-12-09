#!/usr/bin/env python3
"""Drain launcher output to bounded files without keeping Terminal scrollback."""
import os
from pathlib import Path
import sys

LIMIT = 10 * 1024 * 1024
BACKUPS = 4

def main():
    directory = Path(sys.argv[1])
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'launcher.log'
    output = path.open('ab', buffering=0)
    size = path.stat().st_size
    try:
        while chunk := sys.stdin.buffer.read1(65536):
            while chunk:
                if size >= LIMIT:
                    output.close()
                    for n in range(BACKUPS - 1, 0, -1):
                        source = directory / f'launcher.log.{n}'
                        if source.exists():
                            os.replace(source, directory / f'launcher.log.{n + 1}')
                    if path.exists():
                        os.replace(path, directory / 'launcher.log.1')
                    output = path.open('ab', buffering=0)
                    size = 0
                part, chunk = chunk[:LIMIT - size], chunk[LIMIT - size:]
                output.write(part)
                size += len(part)
    finally:
        output.close()

if __name__ == '__main__':
    main()
