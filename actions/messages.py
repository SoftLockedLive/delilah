"""Texting people from the user's phone (texts.py does the drafting and
sending): who counts as a contact, the offer, and the yes/no/edit answer.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import difflib
import re
import time
import urllib.request

import commands
import persona
import texts
from commands import action, CL, clean, current, NO, Sorry, working, YES


# --- texting for the user ---------------------------------------------------------

NOT_PEOPLE = {"me", "it", "him", "her", "them", "us", "you", "everyone", "google"}


def contact_name(word):
    """Is this word the first name of someone in the user's contacts?"""
    word = clean(word)
    if word in NOT_PEOPLE or re.fullmatch(CL, word):
        return False
    try:
        names = texts.first_names()         # "jamie" is close enough to Jaime
        return word in names or bool(len(word) >= 4 and difflib.get_close_matches(
            word, names, 1, 0.86))
    except Exception:
        return False


def offer_text(job):
    """Hold a drafted text until the user says yes, and ask."""
    job = dict(job, draft=texts.polish(job["draft"]))     # "Okay", capital first letter
    current().pending.clear()
    current().pending.update(kind="text", text=job["draft"], job=job, at=time.monotonic(),
                   fresh=True)
    print("   text for %s (style from %d of the user's texts): %r"
          % (job["name"], len(job["mine"]), job["draft"]), flush=True)
    return "To %s: “%s” Send it?" % (job["name"], job["draft"])


@action("(rules only) Text someone from the user's phone, written the way "
        "the user texts them; always asks before sending.",
        words="the name as they said it, then what to tell them, in plain "
              "words (no emoji or symbols)",
        exact="optional, usually EMPTY: only when the user dictates the "
              "literal words to send ('tell him exactly: be there at 7', "
              "'text her: on my way'). For 'ask Sam what he's up to' leave "
              "it empty: the text is written in the user's style for them",
        needs=("phone_link",), confirm=True, sends_off_device=True)
def text_person(words, exact=""):
    words = re.sub(r"<3|[^\w\s',.?!-]", " ", words)      # no hearts in the name or text
    exact = (exact or "").strip()
    if exact and len(words.split()) <= 3:
        # just a name plus the dictated words: the words are what to tell
        # them, so the person's chat (number, style) is still looked up
        words = "%s to say %s" % (words.strip(" ,"), exact)
    try:
        job = texts.prepare(commands.MODEL, words)
    except texts.NoPhone as e:
        raise Sorry(str(e))
    except urllib.error.URLError:
        raise Sorry(persona.small_talk("asleep"))
    except Exception as e:
        print("text: %r" % e, flush=True)
        raise Sorry("Sorry, I couldn't get that text ready.")
    if "ask" in job:
        heard = persona.name_case(job["heard"])
        names = job["ask"]
        same_first = all(n.lower().split()[0] == job["heard"].split()[0] for n in names)
        line = ("Which %s: %s? Say it again with the full name."
                % (heard, " or ".join(names)) if same_first else
                "I don't have a %s. Closest I've got is %s. Say it again with "
                "the name as it's saved." % (heard, " or ".join(names)))
        # the next thing said is the name; what to tell them is kept
        current().pending.clear()
        current().pending.update(kind="text who", text=job.get("what", ""), at=time.monotonic())
        return persona.NAME, line, line
    if exact.strip() and job.get("name") and job["name"].split()[0].lower() in exact.lower():
        exact = ""                          # "What is Sam up to?": not dictated, invented
    if not job.get("number"):               # no chat/number found: ask what to say
        exact = ""
    if exact and "ask" not in job:          # dictated: the words as said
        job["draft"] = exact
        print("   text: the user's exact words", flush=True)
    if not job.get("what") and not exact:   # "text Jake Smith": and say what?
        current().pending.clear()
        current().pending.update(kind="text what", text=job["name"].lower(), at=time.monotonic())
        line = "Text %s what?" % job["name"]
        return persona.NAME, line, line
    ask = offer_text(job)
    return "Text for " + job["name"], job["draft"], ask


def answer_text(offer, said):
    """The reply to "Send it?": yes sends, no drops it, "say ... instead" or
    "make it shorter" writes it again and asks again. Anything else: not
    sent."""
    job = offer["job"]
    lead = (r"^(?:no |nah |actually |instead |and |ok(?:ay)? |hmm |um |lets |let us |"
            r"can you |could you |maybe |you can |i want to |just )*")
    # the user dictates the words: they are the text, as said
    exact = (re.match(lead + r"(?:change it to|make it say|say|put|send|do|write|"
                      r"how about|what about|go with)(?: (?:her|him|them))?(?: just)? "
                      r"(?!(?:it|that|this|the text|the message|something|a different|"
                      r"another)\b)(.+?)(?: instead)?$", said)
             or re.match(r"^(?:no |nah |nope |actually |know |okay |um |(?:her|him|them) )*"
                         r"just (?!(?:send|do it|say it|"
                         r"that|this|kidding)\b)(.+?)(?: instead)?$", said))
    again = re.match(lead + r"(?:tell (?:him|her|them)(?: to| that)?) (?!it$)(.+)$", said)
    tweak = re.match(lead + r"(?:do )?(?:make it|try again|try it again|redo|rewrite|reword|"
                     r"rephrase|write it again|another|a different|different|something|"
                     r"change it(?! to)|shorter|longer|more |less |nicer|funnier|meaner)", said)
    if exact and not tweak:
        words = exact[1].strip()
        if offer.get("raw", "").rstrip().endswith("?") and not words.endswith("?"):
            words += "?"
        job = dict(job, draft=words)
        print("   text: using the user's own words", flush=True)
        return offer_text(job)
    if again or tweak:
        try:
            job = dict(job, what=again[1] if again else job["what"])
            job["draft"] = texts.draft(commands.MODEL, job["name"], job["what"], job["mine"],
                                       "" if again else said)
        except Exception as e:
            print("text redraft: %r" % e, flush=True)
            return "I couldn't rewrite it. Nothing was sent."
        return offer_text(job)
    if NO.match(said):
        return "Okay, not sent."
    # "send it" works for as long as the draft is held. A bare "yes" only as
    # the very next thing said: later it could be the answer to something
    # else she asked.
    send = re.match(r"^(?:(?:yes|yeah|yep|ok(?:ay)?|sure|alright|just|go ahead and) )*"
                    r"send(?: it| that| the (?:text|message)(?: message)?| this)?\b", said)
    if not (send or (offer.get("fresh") and YES.match(said))):
        # something else was said: the draft stays, unsent, for three minutes
        current().pending.update(offer, fresh=False)
        return None
    try:
        with working("send_text"):          # Google Messages takes a few seconds
            ok = texts.send(job["number"], job["draft"], job.get("conv"))
    except Exception as e:
        print("text send: %r" % e, flush=True)
        ok = False
    print("   text to %s: %s" % (job["name"], "handed to the phone" if ok else "FAILED"),
          flush=True)
    if ok:
        current().text_sent.set()                     # the conversation ends after "Sent."
    return "Sent." if ok else "Your phone didn't take it. Nothing was sent."
