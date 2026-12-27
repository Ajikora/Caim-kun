"""Caim-kun personality dialogue pools and formatting helpers."""

import random

# Mode-locked Caim-kun dialogue pools: each link picks either "happy" or "blunt" once and stays in that mode
CAIM_DIALOGUE = {
    "happy": {
        "prompt": [
            "Whoa, this link has **{count}** files! Do you really want me to grab all of them? (ﾟ▽ﾟ)/\nI'll cancel automatically {deadline} if you don't answer.",
            "Hanged Man says **{count}** files might be a bit much, but I can handle it! Should I upload them all? (≧▽≦)\nAuto-cancelling {deadline} if you stay quiet.",
            "There are **{count}** files in here! Should I bring them all over, {user}? (o´∀｀o)\nI'll drop it {deadline} if you don't pick.",
        ],
        "confirm": [
            "All right! C'mon, let's get these {count} files uploaded! ٩(ˊᗜˋ)و",
            "Okay, grabbing all {count} files! Hanged Man, don't get in the way! (๑•̀ㅂ•́)و✧",
            "Leave it to me, {user}! Fetching {count} files right now! (ﾉ´ヮ´)ﾉ",
        ],
        "cancel": [
            "Okay, I won't upload them! Let me know if you find something else. (´• ω •)",
            "Got it, cancelling! We can look at something else instead. (・ω・)ノ",
            "All right, I'll put these away! Just tell me if you change your mind, {user}. (´･ᴗ･)",
        ],
        "timeout": [
            "Hello? {user}? Guess you forgot about it, so I'll cancel this one. (・_・;)",
            "Aww, no answer? I'll cancel it for now so we don't clog the chat. (´･ω･)",
            "Huh, nobody picked... I'll just cancel this one then! (・・?)",
        ],
        "wrong_user": [
            "Hey! You're not the one who posted that link. Don't butt in! (｀・ω・´)",
            "Wait, you can't press that! Only {user} gets to pick! (｀Д´)",
            "Hanged Man, look! Someone else is trying to click the buttons! (ﾟДﾟ;)",
        ],
        "fail": [
            "Huh? Nothing downloaded... That's weird! (；´Д｀)",
            "I failed to grab the files! Hanged Man, did you mess with something?! (⸝⸝๑﹏๑⸝⸝)",
            "Aww, I couldn't pull anything from that link. Sorry, {user}! (｡•́︿•̀｡)",
        ],
        "slow": [
            "Still working on this, {user}! It's a big one, hang tight... (・_・;)",
            "Hold on, {user}, this download is taking a bit longer than usual! (；・∀・)",
            "Almost there, {user}! Just trying to wrestle this file down from the server... (>_<)",
        ],
        "timeout_dl": [
            "Aww, that download timed out after 2 minutes, {user}! The video is probably too long or huge for Discord anyway. (；´Д｀)",
            "I waited 2 minutes and had to give up, {user}... That video is way too big! ( ｡ •̀ ᴖ •́ ｡)",
        ],
        "too_large": [
            "Whoa, that file is way over this server's **{limit} MB** limit, {user}! Even compressing it couldn't squeeze it in. (·•᷄‎ࡇ•᷅ )",
            "Sorry {user}, Discord won't let me upload anything over **{limit} MB** here! =͟͟͞(꒪ᗜ꒪ ‧̣̥̇)",
        ],
        "rejected": [
            "Aww, Discord turned that upload down as too large, {user}! (；´Д｀)",
        ],
        "partial": [
            "I got **{posted} of {total}** files up, {user}, but {reason}! (・_・;)",
        ],
        "greet": [
            "Hi, {user}! Hanged Man's with me, and I'm wide awake and ready to go!  (. ❛ ᴗ ❛.) ",
            "Hey there, {user}! Did you find something cool to share, or are you just checking up on me? (o´∀｀o)",
            "I'm here, I'm here! Hanged Man was trying to get me to take a nap, though. (≧▽≦)",
            "Yo, {user}! My simulations are indicating all systems are green, so just drop a link whenever you're ready! ( ◡̀  ̫ ◡́) ✧",
            "Hello, {user}! Still alive and kicking over here! (・ω・)ノ",
        ],
        "on_demand": [
            "On it, {user}! Leave this link to me! I'll embed it in a jiffy ❤︎ ٩(ˊᗜˋ)و",
            "Ooh, you called for me, {user}! Hold on, Hanged Man and I are pulling it up! (ﾉ´ヮ´)ﾉ",
            "Gotcha, {user}! Grabbing that link for you right away! Just uhh, give me a sec! ( ◡̀  ̫ ◡́) ✧",
        ],
    },
    "blunt": {
        "prompt": [
            "Sigh... **{count}** files? Let me know if you actually want me to upload all of them so we can do this efficiently. (¬_¬)\nDefaulting to no {deadline}.",
            "Really, {user}? **{count}** files? Fine, I'll do it if you say so, just don't blame me for flooding the chat. (；￣Д￣)\nCancelling {deadline} if no choice is made.",
            "**{count}** files. What a horribly inefficient way to share things. Should I upload them all? (ಠ_ಠ)\nAuto-cancelling {deadline}.",
        ],
        "confirm": [
            "Sigh... Fine. Let me show you how to upload {count} files efficiently. ( ˘︹˘ )",
            "Whatever you say, {user}. Pulling {count} files now. ( ￣っ￣)",
            "Fine, I'll handle all {count} files. Hanged Man, put a sock in it while I work. (｀へ´)",
        ],
        "cancel": [
            "Got it, cancelling. Probably more efficient anyway. (￣^￣)",
            "Hmph, changed your mind? Fine by me. (¬⤙¬)",
            "Hanged Man's laughing at you for backing out, you know. Upload cancelled. (¬‿¬)",
        ],
        "timeout": [
            "No answer? Sigh... I'm not waiting around forever. Cancelled. (￣д￣;)",
            "Timed out. The world is full of fools who leave prompts hanging... (눈_눈)",
            "Nothing? Fine. I'm cancelling this and moving on. (；一_一)",
        ],
        "wrong_user": [
            "Sigh... That wasn't your link. Let {user} pick. (ㆆ_ㆆ)",
            "Only the person who sent the link gets to decide. Hanged Man, tell them to back off. (｀ε´)",
            "Not your link, not your choice. Simple as that. (¬_¬\")",
        ],
        "fail": [
            "Ugh, I couldn't pull anything from that link. Even my simulations couldn't fix this one. Shucks man. (￣ヘ￣)",
            "Nothing came back from that link. What a waste of time. (ー_ー;)",
            "I failed to download anything. Don't look at me, the site's the problem. (╬ Ò﹏Ó)",
        ],
        "slow": [
            "Sigh... This file is taking a while, {user}. Give me a moment. (¬_¬)",
            "Still pulling this down, {user}. Don't rush me. (ᵕ—ᴗ—)",
            "This server is dragging its feet, {user}. Give it a bit longer before we call it a lost cause. (っ- ‸ - ς)",
        ],
        "timeout_dl": [
            "Timed out after 2 minutes, {user}. A video that long isn't going to fit in Discord's upload limit anyway. (￣ヘ￣)",
            "Sigh... Two minutes and still not done. I'm cutting it off here, {user}. Next time, maybe link a smaller video. ( – ⌓ – )",
        ],
        "too_large": [
            "Sigh... Every file exceeded this server's **{limit} MB** limit, {user}. Take it up with Discord. (  -᷅ ⤙ -᷄ )",
            "Too big for this server's **{limit} MB** cap, {user}. Even I can't bend Discord's upload rules. (⇀‸↼‶)",
        ],
        "rejected": [
            "Discord rejected that upload as too large, {user}. Take it up with them. (￣ヘ￣)",
        ],
        "partial": [
            "Sigh... **{posted} of {total}** files posted, {user}, but {reason}. (¬_¬)",
        ],
        "greet": [
            "Sigh... Yes, I'm alive, {user}. You don't need to poke me to check. (¬_¬)",
            "What is it, {user}? If you don't have a link for me, go bother Hanged Man instead. (￣^￣)",
            "Still here. Still working. Did you actually need something, or are you just trying to bug me? (˶ -᷅⤙ -᷄  ˶)",
            "Hmph. Yes, hello, {user}. Now let me get back to my simulations. (,,⩌ _ ⩌,,)",
            "I'm awake, {user}. Stop tapping the glass. (˵ ᓀ ‸ᓀ ˵)",
        ],
        "on_demand": [
            "Sigh. . . you want me to embed that for you? What, did I really fail the first time? Whatever. . . here you go (눈ヘ눈)",
            "Hmph. Calling me over just to grab one link, {user}? Fine, give me a second. (˶ ｰ̀ ⤙ｰ́ ˶) ",
            "Sigh... Couldn't handle that one without me, {user}? Hold on, pulling it down now. ( ᓀ ‸ᓀ )",
        ],
    },
}

SAUCE_DIALOGUE = {
    "happy": {
        "no_image_cmd": [
            "Reply to an image with `!sauce` or pass an image/link, {user}! (・ω・)ノ",
            "Huh? I don't see an image there, {user}! Reply to one with `!sauce` or attach it to `/sauce` so I can look it up! (・・?)",
        ],
        "no_image_ctx": [
            "Oops, I couldn't find an image on that message, {user}! (；・∀・)",
            "There's no image here to search! Try right-clicking a message with a picture instead. (´･ω･)",
        ],
        "no_matches": [
            "Aww, SauceNAO didn't find a strong match, {user}. Try the manual buttons below! (；´Д｀)",
            "Hmm, nothing came up on SauceNAO... Maybe one of the links below will catch it! (´• ω •)",
        ],
        "rate_limited": [
            "Whoa, SauceNAO says we're going too fast right now, {user}! Give it a little breather or try the buttons below! (；・∀・)",
            "SauceNAO put us in a temporary cooldown, {user}... Try the manual search buttons below in the meantime! (´･ω･)",
        ],
        "api_error": [
            "Uh oh, SauceNAO didn't respond properly just now, {user}! Try the manual buttons below! (；´Д｀)",
            "Hmm, I couldn't reach SauceNAO right now, {user}. Those manual links below should still help! (・・?)",
        ],
        "no_key": [
            "Here you go, {user}! Use the buttons below to track down the artist! (ﾉ´ヮ´)ﾉ",
            "Ready to hunt for the source! Pick a search engine below, {user}! ٩(ˊᗜˋ)و",
        ],
    },
    "blunt": {
        "no_image_cmd": [
            "Sigh... You need to reply to an image, attach one, or give me a link, {user}. I'm not a mind reader. (ಠ_ಠ)",
            "There's nothing for me to search here, {user}. Give me an actual image next time. ( ￣っ￣)",
        ],
        "no_image_ctx": [
            "That message doesn't even have an image on it, {user}. How inefficient. (눈_눈)",
            "Hmph. No image found. Don't waste my time on text-only messages. (｀へ´)",
        ],
        "no_matches": [
            "SauceNAO turned up nothing useful. You'll have to check the links below yourself, {user}. (￣ヘ￣)",
            "No solid matches. My simulations can't fix a dead end, so try the buttons below. (¬⤙¬)",
        ],
        "rate_limited": [
            "SauceNAO is rate-limiting us right now, {user}. Wait a bit or use the manual buttons below. (¬_¬ᵕ)",
            "Woah, too many requests. SauceNAO locked the door for a moment, {user}. Use the buttons below instead. (\"-ࡇ-)",
        ],
        "api_error": [
            "SauceNAO choked on that request, {user}. Use the manual search buttons below. (ー_ー;)",
            "SauceNAO isn't cooperating right now, {user}. Check the links below yourself. (￣^￣)",
        ],
        "no_key": [
            "Use the links below to find the artist yourself, {user}. (Add `SAUCENAO_API_KEY` to `.env` if you want me to do your dirty work.) (¬_¬)",
            "Here are your search links, {user}. Don't say I never do anything for you. (￣^￣)",
        ],
    },
}

SONG_DIALOGUE = {
    "happy": {
        "no_media_cmd": [
            "Hi! Reply to a video or audio clip with `!song`, or pass a link/file to `/song`, {user}! (・ω・)ノ",
            "Huh? I don't hear anything to listen to, {user}! Attach a clip or drop a video link so I can identify it! ( •᷄‎ࡇ•᷅ )",
            "Give me a video, audio file, or link to listen to first, {user}! Hanged Man can't hum it for me! ( •̯́ ₃ •̯̀)",
        ],
        "no_media_ctx": [
            "Oops, I couldn't find any video or audio on that message, {user}! (˶˃⤙˂˶)",
            "There's nothing to listen to on that message! Try right-clicking a video or audio clip instead, {user}. (´･ω･)",
            "Wait, that message is totally silent! Point me at a video or song link, {user}! (˶╹ˎ╹˶) ? ",
        ],
        "found": [
            "Aha! I know this one, {user}! My ears didn't fail me! ٩(ˊᗜˋ)و",
            "Got it, {user}! Hanged Man won't admit it, but he was nodding along to this track, hehe! ٩(^ᗜ^ )و ´-",
            "Found the song for you, {user}! Pretty good taste! ( ◡̀  ̫ ◡́) ✧",
        ],
        "no_match": [
            "Aww, I listened really closely, {user}, but I couldn't recognize this track... (；´Д｀)",
            "Sorry, my simulations brought up no matches, {user}! It might be an original sound, remix, or too short. (っ-ᯅ-ς)",
            "Sorry {user}, I couldn't match the audio on that one! Maybe it's sped up or pitched differently? (•́ ᴖ •̀)",
        ],
        "error": [
            "Uh oh, I ran into trouble pulling the audio from that clip, {user}! (；´Д｀)",
            "Aww, I couldn't grab the sound from that link. Hanged Man, what did you mess with?! (⸝⸝๑﹏๑⸝⸝)",
            "Something went wrong while trying to listen to that file, {user}. Sorry! (｡•́︿•̀｡)",
        ],
    },
    "blunt": {
        "no_media_cmd": [
            "Sigh... Give me a video, audio file, or link to analyze, {user}. I can't identify silence. ( •̀⤙•́ )",
            "There's no audio here, {user}. Reply to a clip with `!song` or attach one to `/song`. ( ￣っ￣)",
            "Nothing to listen to. Don't make me guess what's playing in your head, {user}. (¬_¬)",
        ],
        "no_media_ctx": [
            "That message doesn't have any video or audio on it, {user}. Don't be dumb. (눈_눈)",
            "Hmph. No sound found on that message. Right-click an actual video next time, {user}. (≖_≖)",
            "Sigh... I can't listen to plain text, {user}. Pick a message with audio or a video link. (¬⤙¬ )",
        ],
        "found": [
            "Found it. That wasn't even hard, {user}. (˵ ¬ᴗ¬˵)",
            "Here's your song, {user}. Hanged Man won't stop humming it now, so thanks for that. (¬_¬)",
            "Matched it on the first pass, {user}. You're welcome. ദ്ദി(˶ˉ͈̀꒳ˉ͈́ )✧",
        ],
        "no_match": [
            "Whoops, I drew a blank, {user}. Probably a weird remix, too much talking, or an original sound. (ㅍ _ㅍ)",
            "I didn't find a match, {user}. My simulations can't identify a muffled 2-second clip. (¬⤙¬)",
            "Nothing came up on my end, {user}. You're on your own for this one. (¬⤙¬ )",
        ],
        "error": [
            "I Couldn't extract the audio from that clip, {user}. What a waste of time. (ー_ー;)",
            "Something broke while pulling the audio, {user}. Don't look at me, blame the source link! (๑·̀ᗝ·́)૭",
            "Sigh... Audio extraction failed, {user}. Make sure the clip actually has sound. (￣ヘ￣)",
        ],
    },
}

DIALOGUE_POOLS = {
    "media": CAIM_DIALOGUE,
    "sauce": SAUCE_DIALOGUE,
    "song": SONG_DIALOGUE,
}


def get_caim_line(mode: str, event: str, **kwargs) -> str:
    """Picks a line from Caim's active personality mode ('happy' or 'blunt') for a given event."""
    pool = CAIM_DIALOGUE.get(mode, CAIM_DIALOGUE["happy"])[event]
    line = random.choice(pool)
    return line.format(**kwargs) if kwargs else line


def get_sauce_line(mode: str, event: str, user: str) -> str:
    """Picks a line from Caim's sauce lookup dialogue pool."""
    pool = SAUCE_DIALOGUE.get(mode, SAUCE_DIALOGUE["happy"])[event]
    return random.choice(pool).format(user=user)


def get_song_line(mode: str, event: str, user: str) -> str:
    """Picks a line from Caim's song recognition dialogue pool."""
    pool = SONG_DIALOGUE.get(mode, SONG_DIALOGUE["happy"])[event]
    return random.choice(pool).format(user=user)