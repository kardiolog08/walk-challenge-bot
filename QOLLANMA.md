# Challenge nazoratchisi — qo'llanma

> Yangi kompyuterga o'rnatayotgan bo'lsangiz, avval **BOSHLASH.txt** ni o'qing.

## Bu dastur nima qiladi

- Telegramdagi **«Challenge»** papkangizdagi har bir ishtirokchi chatini **sizning akkauntingizdan** kuzatadi (bu bot emas, xabarlar sizning nomingizdan boradi).
- Har kuni 3 ta vazifani tekshiradi: 🎥 **video**, 👣 **qadam** (shagomer skrinshoti), 📖 **kitob**.
- Ishtirokchiga doim **ism + aka/opa** deb murojaat qiladi: «Баходир ака», «Dilnoza opa».
- **20:00** da vazifani to'liq yubormaganlarga eslatma, **22:00** da **$50 jarima** haqida ogohlantirish tayyorlaydi.
  **Har bir eslatma avval boshqaruv botida doktorga ko'rsatiladi** — kimga, qanday matn. Doktor «✅ Ha» bossagina yuboriladi; javob bo'lmasa yoki «❌ Yo'q» desa — hech kimga hech narsa ketmaydi.
- Vazifa kelsa, ishtirokchiga **«✅ Rahmat, Баходир ака! Qabul qilindi: …»** deb javob beradi — doktor botda bir marta ruxsat bergandan keyin (/javoblar).
- **08:00** da kechagi kun yakuni, **23:59** da umumiy hisobot (+ Excel jadval) boshqaruv botiga keladi, jarimalarni hisoblab boradi.
- Papkaga yangi ishtirokchi qo'shsangiz, 10 daqiqa ichida o'zi ko'radi.
- Savol yozganlarga avtomatik javob **bermaydi** (tibbiy savolga sun'iy javob ketmasligi uchun). Ularni o'zingiz ko'rasiz.

Vaqtlar, jarima, matnlar — hammasi `config.toml` va `texts.toml` da. O'zgartirishni Claude'ga aytsangiz, o'zi to'g'rilaydi.

---

## 1-qadam. api_id va api_hash olish (5 daqiqa, bir marta)

1. Brauzerda **https://my.telegram.org** saytini oching.
2. Telefon raqamingizni yozing (`+998...`), Telegram ilovangizga kelgan kodni kiriting.
3. **API development tools** bo'limiga kiring.
4. Formani to'ldiring:
   - App title: `Challenge Nazorat`
   - Short name: `challengenazorat`
   - Platform: `Desktop`
   - qolganini bo'sh qoldiring → **Create application**
5. Ekranda **api_id** (raqam) va **api_hash** (32 belgili) chiqadi. Ularni chatga yoki hech kimga yubormang.

## 2-qadam. Telegramga ulash

1. Dastur papkasidagi (masalan `D:\kardiolog chellenje`) **`login.bat`** ni ikki marta bosing.
2. Ochilgan qora oynaga ketma-ket yozing: api_id → api_hash → telefon raqam → Telegramga kelgan kod → ikki bosqichli parol (bo'lsa; yozganingiz ko'rinmaydi, bu normal).
3. **«✅ Telegramga ulandi»** chiqsa, tayyor. Claude'ga **«login bo'ldi»** deb yozing: u papkani va ishtirokchilarni tekshiradi.

Telegram → Sozlamalar → **Qurilmalar (Devices)** bo'limida «Challenge Nazorat» ko'rinadi. Istalgan vaqt shu yerdan o'chirib, dasturni butunlay to'xtatishingiz mumkin.

## 3-qadam. Test rejimi (kamida 1 kun)

- **`start.bat`** ni ishga tushiring. Qora oyna **ochiq turishi kerak**.
- Test rejimida ishtirokchilarga **hech narsa ketmaydi**. Eslatma rejalari va hisobotlar boshqaruv botiga `🧪 TEST` belgisi bilan keladi (bot ulanmagan bo'lsa — **Saved Messages (Избранное)** chatiga). Botda «✅ Ha» bossangiz ham test rejimida hech kimga yuborilmaydi.
- Matnlar to'g'ri ekanini va kim nima yuborgani to'g'ri aniqlanganini tekshiring.

## 4-qadam. Haqiqiy rejimga o'tish

`config.toml` da:
- `mode = "live"`
- Doktor boshqaruv botiga «👩‍⚕️ Doktor» bo'lib qo'shilgan bo'lishi kerak (5-qadam). Shunda eslatma va xabarlarni faqat u tasdiqlaydi.

Keyin `start.bat` oynasini yopib, qayta oching. (Buni Claude'ga aytsangiz, o'zi qiladi.)

## 5-qadam. Boshqaruv boti (doktor yordamchisi)

1. Telegramda **@BotFather** → `/newbot` → nom (masalan `Kardiolog yordamchisi`) → username (oxiri `bot` bilan, masalan `jms_kardiolog_bot`).
2. BotFather bergan tokenni **hech kimga yubormang**. `bot.bat` ni ishga tushirib, tokenni o'sha oynaga qo'ying.
3. Claude'ga «bot ulandi» deb yozing — u dasturni qayta ishga tushiradi.
4. **Botga odam qo'shish** (tashkilotchi, ertaga doktor):
   - u botni topib **«Start»** bosadi (yoki `/start` yozadi);
   - botdagi tasdiqlovchiga **«🔐 BOTGA KIRISH SO'ROVI»** keladi: ismi, @username va ID si bilan;
   - tasdiqlovchi bosadi:
     - **«👤 Admin»** — tashkilotchi uchun: hisobotlar, eslatma rejalari, buyruqlar;
     - **«👩‍⚕️ Doktor»** — doktor uchun: shundan keyin eslatma va xabarlarni **faqat doktor** tasdiqlaydi;
     - **«❌ Rad etish»** — notanish odam uchun.

   Doktor belgilanmaguncha har bir admin tasdiqlay oladi. Hozircha asosiy akkaunt («Машхура Сирожиддиновна») tasdiqlovchi. Ro'yxat va olib tashlash: `/adminlar`.

Botni o'z akkauntingizdan ochgan bo'lsangiz, keyin doktorga o'tkazish mumkin: @BotFather → `/mybots` → bot → **Transfer Ownership**. Telegram buning uchun sizda **ikki bosqichli parol kamida 7 kun oldin yoqilgan** bo'lishini va doktor avval botga bitta xabar yozishini talab qiladi. Parolni o'zingiz kiritasiz. O'tkazilmasa ham bot ishlayveradi: doktorni 4-banddagidek qo'shish kifoya.

Botdagi buyruqlar:
- `/holat` — kim hali topshirmagan;
- `/hisobot` va `/kecha` — hisobot + Excel;
- `/ismlar` — murojaatlar (to'g'rilash: `/ism 5 Гулнора опа`);
- `/javoblar` — avtomatik javoblar;
- `/adminlar` — botdan kim foydalanadi.

Botga yozilgan xabar, rasm, video yoki ovozli xabar «✅ Ha» bosilgach hamma ishtirokchiga yuboriladi. Uni doktor bo'lmagan admin yozsa, xabar avval doktorga ko'rsatiladi va faqat doktor «✅ Ha» desa tarqatiladi.

---

## Har kuni

- Kompyuter **yoqiq**, internet bor, `start.bat` oynasi **ochiq** bo'lishi kerak.
- Kompyuter uxlab qolmasin: Windows → Sozlamalar → Tizim → Quvvat → Ekran va uyqu → «Uyqu: hech qachon».
- Kompyuter o'chiq bo'lgan kun hisoboti keyingi safar yoqilganda «kechikib» yuboriladi.
- Holatni ko'rish: **`holat.bat`**, hisobotni oldindan ko'rish: **`hisobot.bat`**, yoki Claude'dan «bugun kim tashlamadi?» deb so'rang.

## Vazifa qanday aniqlanadi

| Vazifa | Nima qabul qilinadi |
|---|---|
| 🎥 Video | Har qanday video yoki dumaloq video (kruzhok) |
| 👣 Qadam | Rasm. Izohida «qadam», «km», «shag» bo'lsa — aniq. AI yoqilgan bo'lsa, rasmning o'zidan aniqlaydi va qadam sonini o'qiydi |
| 📖 Kitob | Izohida «kitob», «bet», «o'qidim», «xulosa» bo'lgan rasm yoki matn; ovozli xabar |

AI o'chiq bo'lib, rasm izohsiz kelsa: bo'yi baland skrinshot → qadam, oddiy foto → kitob deb **taxminiy** hisoblanadi (hisobotda belgilanadi).

## Xavfsizlik

- `data` papkasidagi `telegram.session`, `controlbot.session` va `secrets.json` (unda bot tokeni ham bor) — akkauntingizga va botga **kirish kaliti**. Hech kimga bermang, internetga yuklamang, fleshkada ko'chirmang.
- Shubha bo'lsa: Telegram → Sozlamalar → Qurilmalar → «Challenge Nazorat» → **o'chirish**.
- Bot tokeni begona qo'lga o'tgan bo'lsa: @BotFather → `/mybots` → bot → **API Token** → **Revoke**. Keyin yangi tokenni `bot.bat` ga qo'yasiz.
- Dastur faqat «Challenge» papkasidagi chatlarni o'qiydi va faqat ularga yozadi.
- Telegram spam-filtri: xabarlar orasida 4–9 soniya pauza bor. Juda ko'p shikoyat bo'lsa, Telegram akkauntni cheklashi mumkin, shuning uchun matnlar xushmuomala qilingan.

## 6. Ixtiyoriy: rasmlarni AI bilan tekshirish

Claude rasmni ko'rib, qadam skrinshotimi yoki kitobmi aniqlaydi va qadam sonini o'qiydi (`min_steps` ham shunda ishlaydi). Buning uchun **Claude API** kerak. U claude.ai obunasidan alohida, pullik **Claude Console** hisobi.

- 1-usul: `ant auth login`. Claude Console hisobingiz bilan brauzer orqali kirasiz. Windows uchun `ant` dasturi: https://github.com/anthropics/anthropic-cli/releases
- 2-usul: https://platform.claude.com/settings/keys da kalit yarating va **o'zingizning** terminalingizda `setx ANTHROPIC_API_KEY "kalit"` buyrug'ini bajaring. Kalitni chatga yozmang.
- Muhim: agar Claude Code o'z `/login` muddati tugayotganini aytsa, davom etishdan oldin `/login` qiling. Aks holda Claude Code shu Console hisobiga o'tib, suhbatni o'sha hisobdan to'lashi mumkin.
- Taxminiy narx: `claude-opus-5-5` bilan kuniga ~60 rasm ≈ $0.8/kun. `config.toml` da `model = "claude-haiku-5-5"` qilinsa, taxminan 40 baravar arzon.

## Buyruqlar

```
python challenge.py status            bugungi holat (hech kimga yozmaydi)
python challenge.py status --date kecha
python challenge.py report            hisobotni ko'rish   (--send = yuborish)
python challenge.py remind            eslatmani ko'rish   (--send = yuborish)
python challenge.py chat "Ism"        ishtirokchi bilan oxirgi yozishma
python challenge.py folders            Telegram papkalari va a'zolari
python challenge.py selftest           Telegramsiz ichki sinov
```

Jurnal (log): `data\logs\bot.log`. Hisobot jadvallari: `data\reports\`.
