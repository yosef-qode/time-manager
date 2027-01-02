# Changelog

What changed in each build, newest first, in both languages. The Windows build
reads this file and publishes the section for its version into `version.json`,
which is what the app shows under «إيه الجديد» / "What is new" on the update card.
One bullet per change, written the way the app talks to Q: plain, no jargon.
Both blocks are needed; a version with only one of them still ships, and the app
shows the language that exists.

## 1.8.32

### العربية

- الإحصائيات: كل رقم بقى له نسبة من اليوم (٢٤ ساعة) ونسبة من وقت تشغيل الكمبيوتر، وتقدر تقفلهم من الإعدادات ← المظهر.
- شريط كل بند بقى بطوله الحقيقي بالظبط من غير تدرّج يخلي الطول مش مظبوط.
- القيمة في كروت «أطول يوم» و«المتوسط في اليوم المسجل» مبتتقطعش ولا بتتقسم على سطرين، فمبقتش تبان كرقم غلط.
- الإعدادات اتقسمت أقسام: قائمة على اليمين وزرار رجوع، ولو كنت في المذاكرة ودوست إعدادات بيفتحلك إعدادات المذاكرة على طول.

### English

- Statistics: every figure now carries its share of the day (24 hours) and of the computer's uptime, both switchable in Settings, Appearance.
- Each bar is exactly its own length now, with no gradient stretching it.
- The value in the "longest day" and "average day" cards no longer wraps or clips, so it cannot read as a different number.
- Settings is split into sections: a list on the reading edge, a back button, and opening Settings from the study screen lands on the study section.

## 1.8.31

### العربية

- إصلاح مهم: البرنامج كان بيقفل أول ما يفتح لأن سجل اليوم كان بيكتب بداية السطر بتوقيت ونهايته من غيره، وصفحة اليوم بتطرح الاتنين. اتصلح من الاتجاهين: الكتابة بقت متسقة، والقراءة بقت تستحمل السطور القديمة. وصفحة اليوم مبقتش تقدر تقفل النافذة لو فيها سطر مش مفهوم — بتقول إنها مش قادرة تقراه وتكمّل.

### English

- Startup fix: the app closed on launch because the day log wrote each row's start with a timezone and its end without one, and the day screen subtracts the two. Fixed on both sides: the writer keeps one convention, the reader accepts the rows already stored. The day screen can also no longer take the window down over a row it cannot read.

## 1.8.30

### العربية

- شاشة «التشخيص» في الإعدادات: بتجرب الحاجات اللي البرنامج بيعتمد عليها على الجهاز فعلًا (الإحساس بالسكون، النافذة اللي في المقدمة، منفذ المتصفح، ملفات الإضافة، الكتابة في الملف الشخصي) وتقول أنهي واحدة مش شغالة.
- لو الإحساس بالسكون واقف، بيظهر تحذير في أول النافذة بدل ما يعدّ وانت بعيد في صمت.

### English

- A Diagnostics row in Settings runs the machine calls the app depends on for real (idle, foreground window, browser port, extension files, profile writes) and says which one is not working.
- If the idle counter is dead, the window shows a warning instead of counting quietly while you are away.

## 1.8.29

### العربية

- التحديث بيقول «إيه الجديد» قبل ما تنزّله، و«لاحقًا» تسيبه لحد النسخة اللي بعدها.
- كارت التحديث تحت عنوان كل شاشة مش فوقه.
- صفحة الأيام: صف الأسبوع بقى سبع كروت ضيقة، ورقم النهاردة أكبر.
- شريط البحث عن تحديث في الإعدادات بيقول إنت على أنهي نسخة، والزرار بقى صغير جنبه.
- لو الربط بالمتصفح واقف، اللوحة بتقول السبب بالعربي بدل رسالة بايثون، وفيه زرار ينقله لمنفذ فاضي.
- زر «تثبيت الإضافة» بدل ما تنسخ أمر في الترمينال.
- رصد الـAFK اشتغل: البرنامج بقى يحس إنك سبت الجهاز، فجلسة المذاكرة بتسألك «لسه بتذاكر؟» وبعدها توقف العداد.

### English

- The update card says what is new before the download, and "Later" puts this version away until the next one.
- The update card sits under each screen's own header instead of above it.
- Day screen: the week row is seven compact cards, and today's total is larger.
- The update row in Settings says which version you are on, with a compact button beside it.
- A dead browser link explains itself in plain words instead of a Python error, with a button that moves it to a free port.
- "Set up the extension" instead of a terminal command to copy.
- AFK detection works: the app notices you left the desk, asks "still studying?", and then stops the clock.

## 1.8.28

### العربية

- أول نسخة فيها كارت تحديث في النافذة، وشريط أسبوع بعرض ثابت.

### English

- First build with the update card in the window, and a fixed-width week strip.
