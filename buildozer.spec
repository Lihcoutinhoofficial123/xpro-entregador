[app]
title = XPRO Entregador
package.name = xproentregador
package.domain = com.xpro
source.dir = .
source.include_exts = py,png,xml,java
source.exclude_dirs = tests,.github
version = 29.0.0
requirements = python3,kivy,requests,pyjnius
orientation = portrait
fullscreen = 0
icon.filename = icon.png
services = Entregador:service.py:foreground:sticky:foregroundServiceType=dataSync
android.permissions = INTERNET,ACCESS_NETWORK_STATE,FOREGROUND_SERVICE,FOREGROUND_SERVICE_DATA_SYNC,WAKE_LOCK,POST_NOTIFICATIONS,RECEIVE_BOOT_COMPLETED,REQUEST_IGNORE_BATTERY_OPTIMIZATIONS
android.api = 34
android.minapi = 26
android.ndk = 28c
android.accept_sdk_license = True
android.archs = arm64-v8a
android.add_src = src/android/java
android.service_class_name = com.xpro.xproentregador.EntregadorServiceBase
android.extra_manifest_application_xml = xml/receivers.xml
p4a.branch = develop
p4a.commit = 9205f9f4ba8596f55dd2842750b42f3b5729ca2f

[buildozer]
log_level = 2
warn_on_root = 1
