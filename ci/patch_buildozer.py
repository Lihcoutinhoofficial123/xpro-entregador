"""Ensina o buildozer 1.5.0 a passar --extra-manifest-application-xml.

O p4a novo aceita esse argumento (declarações dentro de <application>,
ex.: o BootReceiver), mas o buildozer não expõe a chave
android.extra_manifest_application_xml do spec — sem isso o receiver
nunca entrava no manifesto (v14-v16). Patch pequeno e idempotente,
aplicado no CI depois de instalar o buildozer pinado.
"""
import pathlib
import sys

import buildozer.targets.android as android_target

path = pathlib.Path(android_target.__file__)
src = path.read_text()
if "extra_manifest_application_xml" in src:
    print("patch ja aplicado")
    sys.exit(0)

anchor = """        # support for gradle dependencies"""
block = """        # support for extra-manifest-application-xml (patch XPro)
        extra_manifest_application_xml = self.buildozer.config.getdefault(
            'app', 'android.extra_manifest_application_xml', '')
        if extra_manifest_application_xml:
            cmd.append('--extra-manifest-application-xml={}'.format(
                open(extra_manifest_application_xml, 'rt').read()))

"""
assert anchor in src, "ancora do patch nao encontrada no buildozer"
path.write_text(src.replace(anchor, block + anchor, 1))
print("patch aplicado em", path)
