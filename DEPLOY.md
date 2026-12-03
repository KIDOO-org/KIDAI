# تشغيل solo_ai على سيرفر

الفكرة: البرنامج يستمع على `127.0.0.1` فقط، ويقف أمامه Caddy بشهادة HTTPS تلقائية. الدخول برمز سرّي لا يعرفه غيرك.
التصميم لمستخدم واحد: الذاكرة والجلسات والمعرفة مشتركة لكل من يملك الرمز.

## 1) التجهيز

```bash
sudo useradd --system --home /var/lib/solo-ai --shell /usr/sbin/nologin solo
sudo mkdir -p /opt/solo-ai /var/lib/solo-ai
sudo cp solo_ai.py /opt/solo-ai/
sudo python3 -m venv /opt/solo-ai/venv
sudo /opt/solo-ai/venv/bin/pip install numpy
sudo mkdir -p /opt/solo-ai/workspace
sudo chown -R solo: /var/lib/solo-ai /opt/solo-ai/workspace
```

## 2) الرمز والإعدادات

```bash
TOKEN=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')
sudo tee /etc/solo-ai.env >/dev/null <<EOF
SOLO_TOKEN=$TOKEN
SOLO_DATA=/var/lib/solo-ai
SOLO_HOST=127.0.0.1
SOLO_ALLOWED_HOSTS=ai.example.com
EOF
sudo chmod 600 /etc/solo-ai.env
echo "$TOKEN"   # احفظه في مكان آمن
```

غيّر `ai.example.com` إلى نطاقك. البرنامج يرفض الاستماع خارج الجهاز بدون رمز طوله 24 حرفاً على الأقل.

## 3) الخدمة (systemd)

`/etc/systemd/system/solo-ai.service`

```ini
[Unit]
Description=solo_ai
After=network.target

[Service]
User=solo
EnvironmentFile=/etc/solo-ai.env
ExecStart=/opt/solo-ai/venv/bin/python /opt/solo-ai/solo_ai.py --ui 8765
Restart=on-failure
Nice=10
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now solo-ai
sudo systemctl status solo-ai
```

## 4) HTTPS (Caddy)

`/etc/caddy/Caddyfile`

```
ai.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

```bash
sudo systemctl reload caddy
```

لا تفتح المنفذ 8765 في الجدار الناري. افتح 80 و443 فقط. ويجب أن يشير سجل DNS للنطاق إلى السيرفر قبل بدء Caddy.

## 5) الدخول

أول مرة: `https://ai.example.com/?t=الرمز`. بعدها يُحفظ كوكي محمي (HttpOnly وSameSite=Strict وSecure) ويمكنك الدخول بالرابط بدون الرمز.

## 6) بناء الفهرس من ويكيبيديا

حمّل الملف من dumps.wikimedia.org إلى `/var/lib/solo-ai/`، ثم شغّل في `tmux` لأن العملية طويلة:

```bash
sudo -u solo env $(cat /etc/solo-ai.env | xargs) \
  bash -c "printf '/kb limit 20000\n/import_wiki /var/lib/solo-ai/arwiki-latest-pages-articles.xml.bz2\nexit\n' | /opt/solo-ai/venv/bin/python /opt/solo-ai/solo_ai.py"
```

للتجربة أولاً أضف عدداً بعد اسم الملف، مثل `... .xml.bz2 1000`.

## 7) النسخ الاحتياطي

كل البيانات في `/var/lib/solo-ai`. أوقف الخدمة قبل النسخ، أو استعمل `sqlite3 kb.db ".backup copy.db"`:

```bash
sudo systemctl stop solo-ai
sudo tar czf solo-backup-$(date +%F).tgz -C /var/lib solo-ai
sudo systemctl start solo-ai
```

## ملاحظات أمنية

- **الرمز = تحكم كامل.** من يعرفه يقرأ الذاكرة والمحادثات ويشغّل الأدوات. غيّره إن تسرّب (غيّر `SOLO_TOKEN` وأعد تشغيل الخدمة).
- **وضع بلا إنترنت** مفعّل افتراضياً: السيرفر لا يتصل بأي جهة. لا تفعّل `/offline off` إلا إن احتجت البحث الحي.
- **تشغيل الكود (`/py`)** يحتاج Docker أو Podman. بدونهما يُرفض التشغيل. لا تضف المستخدم `solo` إلى مجموعة docker: هذه صلاحية جذر عملياً. إن احتجته فاستعمل Podman بدون جذر لمستخدم مخصص.
- **حد الطلبات:** 240 طلباً في الدقيقة لكل عنوان.
- **التدريب والزحف** يستهلكان المعالج. الخدمة تعمل بأولوية منخفضة (`Nice=10`).
- لم يُختبر هذا الدليل على سيرفر حقيقي. جرّبه على سيرفر تجريبي أولاً.
