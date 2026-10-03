with open("antariksh/proton_live.py", "r") as f:
    text = f.read()

# carefully inject after future import
injection = """
import sys
import os
projects_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../projects"))
if projects_dir not in sys.path:
    sys.path.insert(0, projects_dir)
"""

text = text.replace("from __future__ import annotations", "from __future__ import annotations" + injection)
text = text.replace("from elements import", "from elements import")
text = text.replace("import elements as el", "import elements.elements as el")

with open("antariksh/proton_live.py", "w") as f:
    f.write(text)
