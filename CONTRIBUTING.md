# Contributing to LiveWall

Thanks for helping improve LiveWall!

## Design Principles
- **Zero pip / npm runtime bloat**: LiveWall relies on standard system libraries (`libmpv2`, `GTK 3`, `WebKit2GTK 4.1`, `Python stdlib`, `Pillow`, `python-xlib`, `psutil`).
- **Low idle footprint**: The background daemon stays independent from the WebKit2GTK Manager UI so closing the window reclaims all UI memory.
- **Safety first**: Never delete user video files permanently (`gio trash` only), always validate paths (no traversal), and write config files atomically.

## Local Development & Testing
```bash
# Check required dependencies
./install.sh --check

# Run the unit test suite
python3 -m unittest discover -s tests -v

# Syntax-check Python and shell scripts
python3 -m compileall -q livewall tests bin/livewall bin/livewall-daemon
bash -n install.sh uninstall.sh
```

## Submitting a Pull Request
1. Fork the repository and create a focused branch (`fix/...` or `feat/...`).
2. Add or update unit tests in `tests/` for behavioral changes.
3. Ensure CI checks pass before requesting review.
4. Keep UI wording clean, concise, and hardware-agnostic (no hardcoded resolutions or GPU models).
