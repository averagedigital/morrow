from morrow.intent import Intent


class FixtureIntent:
    async def intent(self, text, recent, reply_to):
        # Deterministic external-model responses for the project’s acceptance conversations.
        cases = {
            "не сохраняй": Intent.plain("discard"),
            "Забудь источник u42": Intent(action="forget", source_ids=["u42"], target="ids"),
            "Я напишу сам, пока не начинай разговор": Intent.plain("pause"),
            "мой факт": Intent.plain("store"),
        }
        return cases.get(text, Intent.plain("talk"))
