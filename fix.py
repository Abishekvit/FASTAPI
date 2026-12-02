import subprocess, re
files = subprocess.check_output(["git","grep","-l","-E","^<<<<<<< "]).decode().split()
for f in files:
    s = open(f, encoding="utf-8", newline="").read()
    s = re.sub(r"<<<<<<< HEAD\r?\n(.*?)=======\r?\n.*?>>>>>>> [^\n]*\n", r"\1", s, flags=re.S)
    open(f, "w", encoding="utf-8", newline="").write(s)
    print("fixed", f)