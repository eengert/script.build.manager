# Reviewed Kodi macOS bundle descriptors

`*.Info.plist` are the unchanged `Kodi.app/Contents/Info.plist` files from the public Kodi 21.1 and 21.3 macOS release
images (`https://mirrors.kodi.tv/releases/osx/{arm64,x86_64}/kodi-21.{1,3}-Omega-*.dmg`, examined read-only in a disposable
scratch mount; nothing was installed or launched). Their SHA-256 digests are the reviewed anchors in
`frozen_install._reviewed_builds()`. The four passive descriptors (`xbmc.core`, `xbmc.gui`, `kodi.resource`,
`xbmc.metadata`) were also compared in both images and in the upstream `21.1-Omega` and `21.3-Omega` source tags: all are
byte-identical to the pins in `_PASSIVE_BUILTINS`.
