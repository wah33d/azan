Run

python azan.py opens the app window. Keep it open (minimized is fine).
  - Each row (Fajr, Sunrise, Asma ul Husna, Dhuhr, Asr, Maghrib, Isha) has an on/off switch,
    an offset in minutes (negative = earlier), a volume slider and a ▶ test button.
  - Press Save to apply changes and store them in config.json.
  - The top shows the clock, the current prayer time, the next event and the time left,
    and what is playing (with a Stop button).
python azan.py --cli runs without a window, in the terminal.
python azan.py --list shows today's times.
python azan.py --test fajr plays one item immediately (fajr, sunrise, asmaul_husna, dhuhr, asr, maghrib, isha).

Audio (audio/ folder): azan_fajar.mp3 (Fajr), azan.mp3 (other prayers),
nature.mp3 (Sunrise), names.mp3 (Asma ul Husna, timed from sunrise).
