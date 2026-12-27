"""Small, offline, reversible copy-edit checks. A rule must explain the entire change."""
import re

CAMBRIDGE = "https://dictionary.cambridge.org/"
PURDUE = "https://owl.purdue.edu/owl/general_writing/"
NIST = ("https://www.nist.gov/pml/special-publication-811/"
        "nist-guide-si-chapter-7-rules-and-style-conventions-expressing-values")

def changed_once(before, after, wrong, right):
    """Match one exact, whole-token substitution, with no incidental second edit."""
    for match in re.finditer(r"(?<!\w)" + re.escape(wrong) + r"(?!\w)", before):
        if before[:match.start()] + right + before[match.end():] == after:
            return True
    return False


def rule_match(before, after, language, preferences):
    for original, preferred in preferences.items():
        if original and preferred and changed_once(before, after, original, preferred):
            return dict(label="Review profile · author preference", quote=f"{original} → {preferred}",
                        reason="Checked against the explicit wording preference in the review profile.")
    if language != "en":
        return None
    if re.match(r"^However (?:the |this |these |we |it |they |there |a |an )", before) and after == "However," + before[7:]:
        return dict(label="Purdue OWL · Commas, 2c", url=PURDUE+"punctuation/commas/extended_rules_for_commas.html",
                    reason="Introductory transitions take a comma before the main clause.")
    for bad, good in (("This are", "This is"), ("These is", "These are"),
                      ("This were", "This was"), ("These was", "These were")):
        if before.startswith(bad+" ") and after == good + before[len(bad):]:
            return dict(label="Cambridge Grammar · This, that, these, those",
                        url=CAMBRIDGE+"us/grammar/british-grammar/this-that-these-and-those",
                        reason="Agreement check for a singular or plural demonstrative subject.")
    for typo in ("occurence", "ocurrence", "occurance"):
        if changed_once(before, after, typo, "occurrence"):
            return dict(label="Cambridge Dictionary", url=CAMBRIDGE+"dictionary/english/occurrence",
                        quote="occurrence", reason="Matches the dictionary spelling.")
    for m in re.finditer(r"(?<![\w.])(\d+(?:\.\d+)?)(kg|mg|mm|cm|mL|mV|kPa|°C)(?![\w-])", before):
        if after == before[:m.end(1)] + " " + before[m.end(1):]:
            return dict(label="NIST SP 811 · §7.2", url=NIST,
                        reason="SI style separates the numerical value and the unit symbol with a space.")
    return None


def serial_comma(before, after):
    """Style guides differ. A possible list is a cue to consult the journal, never a proof."""
    for text, other in ((before, after), (after, before)):
        for m in re.finditer(r", (?=(?:and|or)\b)", text):
            if "," in text[:m.start()] and text[:m.start()] + text[m.start()+1:] == other:
                return dict(status="unverified", style="serial_comma", reason="Possible serial comma. Guides differ. Check the target journal.",
                            alternatives=[
                                dict(label="Texas A&M Veterinary Medicine · p. 6",
                                     url="https://vetmed.tamu.edu/files/vetmed/aavmc-award/2016/CVMStyleGuide.pdf#page=6",
                                     summary="This guide recommends the serial comma."),
                                dict(label="Texas A&M Health · Commas",
                                     url="https://styleguide.health.tamu.edu/glossary/commas/",
                                     summary="For short lists, this guide generally omits it unless the meaning is unclear.")])
