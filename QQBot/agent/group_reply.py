from dataclasses import dataclass, field, replace

from lib.button_spec import to_text

@dataclass
class GroupReply:
    title:str
    lines:list=field(default_factory=list)
    rows:list=field(default_factory=list)
    command_fallback: bool = False

    def _body(self, text, include_commands):
        footer = to_text(self.rows) if include_commands and self.command_fallback else ""
        if footer:
            footer = "群内请先 @ 机器人。\n" + footer
            return text[:1200 - len(footer) - 2].rstrip() + "\n\n" + footer
        return text[:1200]

    def plain(self):
        return self._body('【'+self.title+'】\n'+'\n'.join(self.lines), True)

    def markdown(self, *, fallback=False):
        def clean(text):return str(text).replace('`','').replace('<','＜').replace('>','＞').replace('*','＊')
        return self._body('## '+clean(self.title)+'\n'+'\n'.join('- '+clean(line) for line in self.lines), fallback)
    async def send(self,sender):
        from .conversation_events import observe_command

        from .group_growth import take_notice
        note = take_notice()
        reply = replace(self, lines=[note, *self.lines]) if note else self
        plain = reply.plain()
        if self.rows and hasattr(sender, 'send_group_keyboard'):
            options = {"fallback_markdown": reply.markdown(fallback=True)} if self.command_fallback else {}
            result = await sender.send_group_keyboard(reply.markdown(), self.rows, plain, **options)
        elif hasattr(sender, 'send_group_markdown'):
            result = await sender.send_group_markdown(reply.markdown(fallback=True), plain)
        elif direct := getattr(sender, 'send_group_text', None):
            result = await direct(plain)
        else:
            await sender.send_text(plain)
            result = 'sent'
        if result == 'sent':
            observe_command(plain)
        return result
