"""Audit ZIP structure, hashes and private markers, including frozen Python code."""
import argparse
import json
import marshal
from pathlib import Path
import sys
import tempfile
import types
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from sssm.updater import digest, safe_members
from PyInstaller.archive.readers import CArchiveReader


def audit(archive, markers):
    findings=[]
    checked=[0]
    def inspect(value, location):
        if isinstance(value, types.CodeType):
            inspect(value.co_filename,location)
            for constant in value.co_consts:inspect(constant,location)
        elif isinstance(value,(str,bytes)):
            checked[0]+=1
            raw=value if isinstance(value,bytes) else value.encode('utf-8')
            if any(marker.encode('utf-8').lower() in raw.lower() or marker.encode('utf-16le').lower() in raw.lower() for marker in markers):
                findings.append(location)
        elif isinstance(value,(tuple,list)):
            for item in value:inspect(item,location)
    scratch=ROOT/'.build/audit';scratch.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as folder, zipfile.ZipFile(archive) as bundle:
        safe_members(bundle)
        assert bundle.testzip() is None
        for entry in bundle.infolist():
            contents=bundle.read(entry)
            inspect(contents,entry.filename)
            if entry.filename.endswith('.exe'):
                target=Path(folder)/Path(entry.filename).name;target.write_bytes(contents)
                try:reader=CArchiveReader(target)
                except Exception:continue
                for name,metadata in reader.toc.items():
                    if metadata[-1]=='s':
                        inspect(marshal.loads(reader.extract(name)),entry.filename+':'+name)
                    if metadata[-1]=='z':
                        embedded=reader.open_embedded_archive(name)
                        for module in embedded.toc:
                            inspect(embedded.extract(module),entry.filename+':'+module)
            if entry.filename.endswith('base_library.zip'):
                import io
                with zipfile.ZipFile(io.BytesIO(contents)) as standard:
                    for name in standard.namelist():
                        if name.endswith('.pyc'):inspect(marshal.loads(standard.read(name)[16:]),entry.filename+':'+name)
        metadata=json.loads(bundle.read('SSSM_Portable/release.json'))
        count=len(bundle.infolist())
    checksum=digest(archive)
    expected=archive.with_suffix('.zip.sha256').read_text().split()[0]
    assert checksum==expected
    report=dict(version=metadata['version'],files=count,sha256=checksum,private_marker_findings=sorted(set(findings)),values_checked=checked[0],structure_valid=True)
    print(json.dumps(report,indent=2))
    if findings:raise SystemExit(1)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('archive',type=Path);parser.add_argument('--private-marker',action='append',default=[])
    args=parser.parse_args();audit(args.archive,args.private_marker)
