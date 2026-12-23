name = 'Stellar Image Viewer'
a = Analysis(['viewer.py'], datas=[('assets/Viewer.png', 'assets')])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, console=False)
bundle = COLLECT(exe, a.binaries, a.datas, name=name)
app = BUNDLE(bundle, name=name + '.app', bundle_identifier='com.stellar.imageviewer',
             icon='assets/Viewer.icns',
             info_plist={
                 'CFBundleShortVersionString': '1.0.1',
                 'CFBundleVersion': '2',
                 'CFBundleDocumentTypes': [{
                     'CFBundleTypeName': 'Image',
                     'CFBundleTypeRole': 'Viewer',
                     'LSHandlerRank': 'Alternate',
                     'LSItemContentTypes': [
                         'public.jpeg', 'public.png', 'public.heic', 'public.heif',
                         'public.tiff', 'com.compuserve.gif', 'com.microsoft.bmp',
                         'com.microsoft.ico', 'com.apple.icns', 'public.svg-image',
                         'org.webmproject.webp', 'public.jpeg-2000', 'com.truevision.tga-image'
                     ],
                 }],
             })
