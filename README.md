# BTU Auto-chooser

**ავტომატური კურსის არჩევა** BTU-ს classroom.btu.edu.ge სისტემაში. აპლიკაცია ავტომატურად დააჭერს „არჩევა“ ღილაკს, როცა სასურველ ჯგუფში ლექტორების ლიმიტი გახდება თავისუფალი.

---

## რა გჭირდებათ (მოთხოვნები)

- **macOS** ან **Windows** (სტატიაში აიღებთ macOS)
- **Docker Desktop** — [ჩამოტვირთეთ აქ](https://www.docker.com/products/docker-desktop/)
- **BTU ელფოსტა** — `თქვენი.სახელი@btu.edu.ge` (Google-ზე დაფუძნებული)
- **GitHub** — რომ პროექტი ჩამოწიოთ

---

## ნაბიჯი 1: პროექტის ჩამოწერა

1. გახსენით [GitHub-ზე პროექტის გვერდი](https://github.com/datotoda/btu-autochooser)
2. დააჭირეთ მწვანე ღილაკს **„Code“** და აირჩიეთ **„Download ZIP“**
3. დააარქივეთ ფაილი და გახსენით `btu-autochooser` ფოლდერი  
   **ან** თუ იყენებთ Terminal-ს:
   ```bash
   git clone https://github.com/datotoda/btu-autochooser.git
   cd btu-autochooser
   ```

---

## ნაბიჯი 2: Docker Desktop-ის ინსტალაცია

1. ჩამოტვირთეთ და დააინსტალირეთ [Docker Desktop](https://www.docker.com/products/docker-desktop/)
2. გაუშვით Docker Desktop და დაელოდეთ, სანამ ზედა მარცხენა კუთხეში ჩანს „Docker Desktop is running“
3. Terminal (ან Command Prompt) გახსენით

---

## ნაბიჯი 3: Google პაროლის მომზადება

აპლიკაცია BTU-ში შესასვლელად იყენებს Google-ს. თუ ორფაქტორულ ავთენტიფიკაციას (2FA) იყენებთ, საჭიროა **App Password**.

### 2FA ჩართული გაქვთ?

**არა** → გამოიყენეთ ჩვეულებრივი პაროლი.

**დიახ** → შექმენით App Password:

1. გახსენით [Google Account → Security](https://myaccount.google.com/security)
2. გადადით **„2-Step Verification“** → **„App passwords“**
3. აირჩიეთ „Select app“ → **„Mail“**, „Select device“ → **„Other“** და დაწერეთ „BTU Auto-chooser“
4. დააჭირეთ **„Generate“**
5. გამოჩნდება **16-ნიშნა პაროლი** (მაგ: `abcd efgh ijkl mnop`) — **შეინახეთ**, ეს მოგვიანებით Dashboard-ში შეიყვანთ

---

## ნაბიჯი 4: აპლიკაციის გაშვება

1. Terminal გახსენით და გადადით პროექტის ფოლდერში:
   ```bash
   cd ~/Downloads/btu-autochooser
   ```
   (ან სადაც გაქვთ ჩამოწერილი პროექტი)

2. გაუშვით აპლიკაცია:
   ```bash
   docker compose up -d --build
   ```

3. პირველ გაშვებაზე Docker აწყობს გამოსახულებას — რამდენიმე წუთი წასვლის. შემდეგ კონტეინერი ჩართული იქნება ფონზე.

4. გახსენით ბრაუზერში: **http://localhost:5001**

ეს არის **Dashboard** — ამ გვერდის გამოყენებით მართავთ აპლიკაციას.

---

## ნაბიჯი 5: ელფოსტის და პაროლის შეყვანა (Credentials)

პაროლები ინახება **დაშიფრულად** ბაზაში — ხილულად არასდროს ინახება.

1. Dashboard-ის ზედა ნაწილში იხილავთ **„Google credentials (BTU login)“** პანელს
2. შეიყვანეთ **BTU ელფოსტა** (მაგ: `თქვენი.სახელი@btu.edu.ge`)
3. შეიყვანეთ **პაროლი** (ან App Password, თუ 2FA გაქვთ)
4. დააჭირეთ **„Save credentials“**
5. წარმატების შემთხვევაში გამოჩნდება „Configured: xxx***@btu.edu.ge“

---

## ნაბიჯი 6: Dashboard-ის გამოყენება

### 6.1 მთავარი პანელები

- **Google credentials** — BTU-ში შესასვლელი ელფოსტა და პაროლი (დაშიფრული). პირველ რიგში ეს უნდა დააყენოთ.
- **Live Activity** — ცოცხალი ლოგი: რას აკეთებს აპლიკაცია (ბრაუზერის გახსნა, ლოგინი, კურსებზე გადასვლა, „არჩევა“ დაჭერა და ა.შ.).
- **Chooser** — ავტომატური არჩევის მოთხოვნის გაშვება/გაჩერება:
  - **Pause chooser** — შეაჩერებს ბრაუზერს და არჩევის ციკლს
  - **Resume chooser** — გააგრძელებს მუშაობას
- **Discovery** — ფონურად ათვალიერებს BTU-ს კურსებს და განაახლებს სიას:
  - **Pause discovery** / **Resume discovery** — Discovery-ს დაპაუზება/გაგრძელება.

### 6.2 კურსების დამატება (Courses to auto-choose)

აპლიკაცია მხოლოდ იმ კურსებს შეარჩევს, რომლებიც **„Courses to auto-choose“** პანელში დაუმატებთ.

**ვარიანტი A — ხელით დამატება:**

1. **Course URL** — კურსის გვერდის ბმული, მაგალითად:
   ```
   https://classroom.btu.edu.ge/ge/student/me/course/index/123
   ```
2. **Group number** — ჯგუფის ნომერი (მაგ: `1`, `2.1`, `3`)
3. დააჭირეთ **Add target**

**ვარიანტი B — Discovery-დან არჩევა:**

1. გადადით ქვემოთ **„Discovered courses“** ცხრილზე
2. იპოვეთ სასურველი კურსი და დააჭირეთ **„Add to auto-choose“**
3. გამოჩნდება ფანჯარა — აირჩიეთ ჯგუფის ნომერი და დაადასტურეთ

### 6.3 შეტყობინებები (Notifications)

სამი პანელი:

- **Updated** — კურსებში შეცვლები (ლექტორები, ჯგუფების შეცვლა)
- **New** — ახალი კურსები Discovery-მ
- **Chosen by auto-chooser** — რა კურსები წარმატებით აირჩა აპლიკაციამ

### 6.4 Discovered courses

აქ ჩანს Discovery-ს მიერ ნაპოვნი კურსები. შეგიძლიათ:

- გაფილტროთ სახელით
- გაშლოთ კურსი და ნახოთ ჯგუფები
- დააჭიროთ **„Add to auto-choose“** სასურველი ჯგუფისთვის

---

## ნაბიჯი 7: მუშაობის მიმოხილვა

1. Dashboard-ზე დაამატეთ მინიმუმ ერთი კურსი „Courses to auto-choose“-ში
2. თუ Chooser დაპაუზებულია — დააჭირეთ **Resume chooser**
3. ლოგებში (Live Activity) უნდა ნახოთ:
   - „Browser started“, „Login done“, „Opening tabs“ / „Started single-tab mode“
4. აპლიკაცია განაგრძობს შემოწმებას და როცა ჯგუფი გახდება თავისუფალი, ავტომატურად დააჭერს „არჩევა“
5. წარმატების შემთხვევაში შეტყობინება გამოჩნდება **„Chosen by auto-chooser“**-ში

---

## ნაბიჯი 8: ღამით გაშვება (Mac-ზე)

Mac-ის ძილის რეჟიმში Docker ჩერდება. რომ აპლიკაცია მუშაობდეს მთელი ღამე:

1. გახსენით Terminal
2. გაუშვით:
   ```bash
   caffeinate -i -s
   ```
3. დატოვეთ ეს ფანჯარა ღია — Mac არ დაიძინებს
4. გასაჩერებლად დააჭირეთ **Ctrl+C** Terminal-ში

---

## აპლიკაციის გაჩერება

```bash
docker compose down
```

ეს ჩერდება კონტეინერი. მონაცემები (კურსები, სამიზნეები) ინახება Docker volume-ში და შემდეგ გაშვებაზე აღდგება.

---

## ლოგების ნახვა

შეგიძლიათ მუშაობის დეტალური ლოგის ნახვა:

```bash
docker compose logs -f
```

გასასვლელად: **Ctrl+C**

---

## პრობლემების მოგვარება

### „The path is not a valid file: /usr/bin/chromium-driver“

ეს მოგვიანებით უკვე გასწორებულია. თუ მაინც ჩნდება, გადაამოწმეთ `docker-compose.yml` — `CHROMEDRIVER_PATH` უნდა იყოს `/usr/bin/chromedriver`.

### Dashboard არ იხსნება

- გადაამოწმეთ, რომ Docker Desktop მუშაობს
- გაუშვით `docker compose up -d --build` კიდევ ერთხელ
- სცადეთ მისამართი: http://127.0.0.1:5001

### Google-ში შესვლა არ მუშაობს

- გადაამოწმეთ **Dashboard → Google credentials** — ელფოსტა და პაროლი სწორად არის შეყვანილი
- 2FA-ის შემთხვევაში გამოიყენეთ **App Password**, არა მთავარი პაროლი

### კურსი არ ირჩევა

- შეამოწმეთ „Courses to auto-choose“ — სულ მცირე ერთი კურსი დამატებული უნდა იყოს
- დაარწმუნდით, რომ Chooser **არ არის** დაპაუზებული
- გადაამოწმეთ, რომ URL და ჯგუფის ნომერი სწორია

---

## Screenshots

![Screenshot 2023-09-13 170900](https://github.com/datotoda/btu-autochooser/assets/43440580/e27f9c60-499f-4f14-b2e6-01fb0931eefb)
![New Project](https://github.com/datotoda/btu-autochooser/assets/43440580/5637dcd0-260c-4d77-84c5-e5a0212d87f1)
![New Project (1)](https://github.com/datotoda/btu-autochooser/assets/43440580/3d94378a-98e8-472b-9580-c64dfbc608fa)
![New Project (2)](https://github.com/datotoda/btu-autochooser/assets/43440580/c89d9144-7ba5-424f-8658-7c2d38df7afa)
