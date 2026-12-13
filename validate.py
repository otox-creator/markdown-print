#!/usr/bin/env python3
"""Compatibility entry point. See mdprint-validate --help."""

from markdown_print.validation import main

if __name__ == "__main__":
    raise SystemExit(main())
