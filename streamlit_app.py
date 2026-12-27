"""
Thin launcher for `streamlit run streamlit_app.py`.

The app itself lives in ``src/medtriage/ui/streamlit_app.py``. This file exists
so the two-entry-point contract keeps working:

* ``streamlit run streamlit_app.py`` from the repository root, and
* Streamlit Community Cloud, which runs this exact path with only
  ``requirements.txt`` installed (so the package is *not* pip-installed there).

Both need ``src/`` on ``sys.path`` when the package has not been installed, which
is why the bootstrap below is not conditional on the install succeeding.

``runpy`` executes the module with ``__name__ == "__main__"``, so the app behaves
exactly as it did when it lived at the root: same order of ``st`` calls, same
``st.set_page_config`` first, same ``st.stop()`` handling.
"""

import os
import runpy
import sys

_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

runpy.run_module("medtriage.ui.streamlit_app", run_name="__main__")
