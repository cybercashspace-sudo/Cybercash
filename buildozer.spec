[app]
title = CYBER CASH
package.name = cybercash
package.domain = org.cybercash
icon.filename = assets/cybercash_icon.png
presplash.filename = assets/cybercash_presplash.png
android.presplash_color = #05080D
source.dir = .
source.include_exts = py,kv,json,png,jpg,jpeg,atlas,ttf,otf,mp4
source.exclude_dirs = .buildozer,.buildozer-venv,.git,.github,.kivy_runtime,.venv,.pytest_cache,.qodo,.vscode,.ci-android-src,ci_android_src,build,dist,android_build,node_modules,venv,Lib,Scripts,DLLs,include,libs,Tools,tcl,share,backend,frontend,kivy_frontend,admin-panel,Admin_Dashboard,BoG_Submission_Pack,Compliance_Policies,Doc,postgres_local,public,cyber_cash,tests,__pycache__
source.exclude_patterns = .env,.env.*,backend/.env,**/.env,**/.env.*,*.log,*.pdb,*.dll,*.exe,*.pyc,*.db,*.env,*.key,package-lock.json,package.json,user_data.json,session.json,start_test.txt,README*,LICENSE*,CYBERCASH_FULL_APP.zip,test_*.py,*_test.py,*/test_*.py,*/tests/*,*/__pycache__/*,__pycache__/*,screens/virtual_card.py,screens/statement_service.py,utils/security.py
version = 1.0.6
android.numeric_version = 6
requirements = python3,kivy,kivymd==1.2.0,requests,charset-normalizer,Pillow,python-dotenv,pyjnius
android.add_src = android_src/org/cybercash/security,android_src/org/cybercash/notifications
android.add_resources = android_res
android.gradle_dependencies = androidx.datastore:datastore-preferences:1.1.7,androidx.datastore:datastore-preferences-android:1.1.7,com.google.firebase:firebase-messaging:26.0.3
p4a.url = https://github.com/kivy/python-for-android.git
p4a.branch = v2024.01.21
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,ACCESS_NETWORK_STATE,VIBRATE,READ_EXTERNAL_STORAGE,READ_MEDIA_IMAGES,USE_BIOMETRIC,USE_FINGERPRINT,POST_NOTIFICATIONS
android.api = 34
android.minapi = 24
android.ndk = 25b
android.archs = arm64-v8a, armeabi-v7a
# CI distributes signed APKs for direct installation and in-app updates.
android.release_artifact = apk
android.enable_androidx = True
android.accept_sdk_license = True
android.logcat_filters = *:S python:D

[buildozer]
log_level = 1
warn_on_root = 0

[python]
python_version = 3

[p4a]
p4a.branch = v2024.01.21
#p4a.extra_args =
