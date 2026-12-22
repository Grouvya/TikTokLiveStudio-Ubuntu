# Contributing

Contributions, bug reports, and packaging improvements for Ubuntu releases are very welcome!

## Development Setup

```bash
git clone https://github.com/Grouvya/TikTokLiveStudio-Ubuntu.git
cd TikTokLiveStudio-Ubuntu
python3 -m unittest discover -s tests -v
python3 -m ttls_ubuntu gui
```

## Before Opening a PR

1. Run unit tests: `python3 -m unittest discover -s tests -v`
2. Check shell scripts: `bash -n scripts/*.sh`
3. Validate desktop & AppStream files:
   ```bash
   desktop-file-validate packaging/desktop/io.github.tiktok_live_studio_ubuntu.desktop
   appstreamcli validate --no-net packaging/metainfo/io.github.tiktok_live_studio_ubuntu.metainfo.xml
   ```
4. Verify `.deb` build: `./scripts/build_deb.sh`
