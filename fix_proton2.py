with open("antariksh/proton_live.py", "r") as f:
    text = f.read()
    
injection = """import sys
import os
projects_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../projects"))
if projects_dir not in sys.path:
    sys.path.insert(0, projects_dir)
"""

parts = text.split('"""\n', 2)
if len(parts) >= 3:
    new_text = parts[0] + '"""\n' + parts[1] + '"""\n' + injection + parts[2]
else:
    new_text = injection + "\n" + text

# Keep the _tsym_ownership import mapping to elements if it was there (proton_live doesn't use elements directly? Wait, the previous fix applied to it too)
new_text = new_text.replace("from elements import", "from elements import")
new_text = new_text.replace("import elements as el", "import elements.elements as el")
new_text = new_text.replace("from broker_primitives", "from elements.broker_primitives")

with open("antariksh/proton_live.py", "w") as f:
    f.write(new_text)
