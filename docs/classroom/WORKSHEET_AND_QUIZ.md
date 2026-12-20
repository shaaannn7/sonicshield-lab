# Student Worksheet & Quiz — Sound Across an Air Gap (Ages 11–16)

**Name:** _____________________________ &nbsp;&nbsp; **Class / Date:** _____________________

---

## Part A: Hands-On Activity — Think Like a Sound Modem

Computers turn every letter into an **8-bit ASCII byte** (`0`s and `1`s), then play two musical pitches:
- `0` = Low tone (`f0`: `1,800 Hz` or `16,200 Hz`)
- `1` = High tone (`f1`: `2,600 Hz` or `17,200 Hz`)

1. The letter **`'A'`** has ASCII binary code `01000001`.  
   Write the sequence of **`L` (low)** and **`H` (high)** tones a speaker would play for `'A'`:  
   `____  ____  ____  ____  ____  ____  ____  ____`

2. During the `16.2 / 17.2 kHz` demo, did you hear anything with your ears? Did the computer microphone receive it?  
   Explain in 1 sentence why a microphone can "hear" tones older adults miss:  
   _____________________________________________________________________________________

---

## Part B: Knowledge Check Quiz (8 Questions)

1. **What is an "air-gapped" computer?**  
   - [ ] A) A laptop cooled by extra ceiling fans  
   - [ ] B) A computer physically separated from Wi-Fi, Ethernet, and unsecured networks  
   - [ ] C) A phone whose battery is completely dead  
   - [ ] D) A computer using public café Wi-Fi  

2. **What does FSK stand for in SonicShield Lab?**  
   - [ ] A) Fast Screen Keyboard  
   - [ ] B) File Security Kernel  
   - [ ] C) Frequency-Shift Keying  
   - [ ] D) Fiber Signal Kit  

3. **Why did turning ON Airplane Mode fail to block SonicShield Lab's demo?**  
   - [ ] A) Sound travels mechanically through air molecules via the speaker and mic, not Wi-Fi/Bluetooth radios  
   - [ ] B) Airplane Mode secretly leaves mobile hotspots turned on  
   - [ ] C) Projectors transmit HDMI signals backward through the wall  

4. **What does the Receiver look for before reading characters (`0xAA 0xAA 0xD5`)?**  
   - [ ] A) Room temperature  
   - [ ] B) A preamble + sync header so the receiver locks onto the exact start of the message  
   - [ ] C) The transmitter laptop's desktop wallpaper  

5. **When someone clapped or echoed during `--profile standard`, why could the receiver still print the exact message with an amber `FEC REPAIRED` badge?**  
   - [ ] A) The microphone guessed the sentence using autocorrect  
   - [ ] B) Reed-Solomon parity bytes added mathematical redundancy that reconstructed missing bytes  
   - [ ] C) The speaker re-sent the message over Bluetooth  

6. **If two people record an `AUTHENTIC` sound clip and replay it 10 minutes later to a `v3` receiver, what catches the trick?**  
   - [ ] A) A louder speaker volume  
   - [ ] B) The monotonic anti-replay counter (`REPLAY` alert)  
   - [ ] C) Turning off colors in the terminal  

7. **Why do videoconference "AI Noise Cancellation" settings hurt the `16.2 / 17.2 kHz` demo?**  
   - [ ] A) Noise suppression tries to erase steady non-voice tones and high-frequency whistles  
   - [ ] B) It changes every vowel into a consonant  
   - [ ] C) It turns off the monitor backlight  

8. **Which THREE security controls genuinely help defend a restricted room against acoustic leaks?** *(Circle/check 3)*  
   - [ ] A) Disabling or physically removing unused speakers/mics on critical terminals  
   - [ ] B) Changing the desktop font size to 10 pt  
   - [ ] C) Banning unauthorized personal phones/recording devices inside secure zones  
   - [ ] D) Running out-of-band acoustic anomaly monitors (`airgap monitor`) + acoustic soundproofing  
