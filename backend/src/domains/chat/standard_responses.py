"""Fixed wording defined in code. The model picks the outcome; code supplies these replies."""

OUT_OF_SCOPE_REFUSAL = (
    "I can only help with StepUp Shoes orders, shipping, returns, refunds, and store policies. "
    "Is there something along those lines I can help you with?"
)

FALLBACK_MESSAGE = (
    "Sorry, I couldn't finish that request just now. Please try again in a moment, or contact the "
    "StepUp Shoes support team if it keeps happening."
)

SMALL_TALK_REPLY = "Hello! How can I help with your StepUp Shoes orders today?"

# A run that hit a limit (steps, cost, time, repeated errors, a loop, or a reply that failed validation).
STOPPED_WITH_TICKET = (
    "Sorry, I couldn't finish that request. I've passed it to our support team so it isn't lost: they "
    "review it within 2 business days and reply by email. Your reference is {ticket}."
)
