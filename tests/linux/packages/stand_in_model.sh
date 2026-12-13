# Sourced by try_package.sh and try_desktop.sh, as root, after Harbor's package is installed:
# an engine that needs no model, and a model file that looks checked. Sets $tree.
tree=/usr/lib/harbor/lib/harbor
as_person() { su person -s /bin/sh -c "cd /home/person; export HOME=/home/person LANG=C.UTF-8; $*"; }
stand_in_model() {
    mv "$tree/engine/llama-server" "$tree/engine/llama-server.real"
    cp /repo/tests/linux/packages/stand_in_engine.py "$tree/engine/llama-server"
    cp /repo/tests/linux/harness/openai_server.py "$tree/engine/openai_server.py"
    chmod 755 "$tree/engine/llama-server"
    # The model file only has to look like the checked download: right size, and its stamp.
    as_person "/usr/bin/python3 -c \"
import json, os, pathlib
os.umask(0o077)
lock = json.load(open('/usr/lib/harbor/share/harbor/engine.lock.json'))['models'][0]
path = pathlib.Path.home() / '.moe/engine/models' / lock['file']
path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
path.touch(); os.truncate(path, lock['size'])
i = path.stat()
path.with_name(path.name + '.verified').write_text(json.dumps(
    {'size': i.st_size, 'mtime_ns': i.st_mtime_ns, 'ino': i.st_ino, 'sha256': lock['sha256']}))\""
}
