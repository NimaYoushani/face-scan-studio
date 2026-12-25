"""`python -m app.validation <package.zip> [--json] [--strict] [--schemas DIR]` - the validator's command line.

(`python -m app.validation.validate_scan_package ...` still works, but Python prints a harmless RuntimeWarning for it
because the package already imported that module; this entry point avoids the warning.)
"""
import sys

from .validate_scan_package import main

if __name__ == "__main__":
    sys.exit(main())
