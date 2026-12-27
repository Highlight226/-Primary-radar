[app]
title = SDI-R Monitor
package.name = sdirmonitor
package.domain = org.sdir
source.dir = .
source.include_exts = py,txt
version = 1.0
requirements = python3,kivy,pytdx,requests,plyer
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,ACCESS_NETWORK_STATE,WAKE_LOCK,POST_NOTIFICATIONS
android.minapi = 24
android.wake_lock = True
android.api = 35
android.ndk = 26b
p4a.branch = master

[buildozer]
log_level = 2
warn_on_root = 1
