#!/data/data/com.termux/files/usr/bin/bash
# 安卓 Termux 一键安装：在手机 Download 目录放好 3 个文件后运行本脚本
# 需要的文件：realtime_interval_sdi.py、run_monitor.py、watchlist.txt
set -e
echo "=== SDI-R Termux setup ==="
pkg update -y
pkg install -y python termux-api
pip install --upgrade pip
pip install pytdx

mkdir -p ~/sdi ~/.shortcuts
termux-setup-storage || true
DL=~/storage/downloads
for f in realtime_interval_sdi.py run_monitor.py watchlist.txt; do
  if [ -f "$DL/$f" ]; then
    cp "$DL/$f" ~/sdi/
  else
    echo "MISSING: $DL/$f  (please copy it to phone Download first)"
  fi
done

cat > ~/.shortcuts/SDI-R-Start.sh <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock
cd ~/sdi
python run_monitor.py --file watchlist.txt --interval 15
EOF
chmod +x ~/.shortcuts/SDI-R-Start.sh

echo "=== DONE ==="
echo "Run now:  cd ~/sdi && python run_monitor.py --file watchlist.txt"
echo "Desktop shortcut: install Termux:Widget, long-press home screen -> Widgets -> Termux:Widget -> SDI-R-Start.sh"
echo "IMPORTANT: disable battery optimization for Termux in Android settings."
