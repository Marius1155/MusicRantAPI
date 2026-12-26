"""Stream the needed tables out of MusicBrainz dump archives straight into COPY (no extraction)."""
import subprocess, sys, tarfile, time

needed = set(open('/data/tables.txt').read().split())
loaded = set()
for archive in sys.argv[1:]:
    bz = subprocess.Popen(['bzip2', '-dc', archive], stdout=subprocess.PIPE, bufsize=1 << 20)
    tf = tarfile.open(fileobj=bz.stdout, mode='r|')
    for m in tf:
        if m.name in ('SCHEMA_SEQUENCE', 'TIMESTAMP', 'REPLICATION_SEQUENCE'):
            print(archive, m.name, tf.extractfile(m).read().decode().strip(), flush=True)
            continue
        if not m.name.startswith('mbdump/'):
            continue
        t = m.name.split('/', 1)[1]
        if t not in needed:
            continue
        start = time.time()
        f = tf.extractfile(m)
        p = subprocess.Popen(['psql', '-U', 'postgres', '-d', 'musicbrainz_mirror', '-v', 'ON_ERROR_STOP=1',
                              '-c', f'\\copy musicbrainz.{t} FROM STDIN'], stdin=subprocess.PIPE)
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            p.stdin.write(chunk)
        p.stdin.close()
        rc = p.wait()
        print(f'{t}: {m.size / 1e9:.2f} GB in {time.time() - start:.0f}s rc={rc}', flush=True)
        if rc != 0:
            sys.exit(f'COPY failed for {t}')
        loaded.add(t)
    bz.wait()
missing = needed - loaded - {'replication_control'}
print('MISSING:', sorted(missing) if missing else 'none', flush=True)
