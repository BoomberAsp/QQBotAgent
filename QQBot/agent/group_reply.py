from dataclasses import dataclass,field

@dataclass
class GroupReply:
    title:str
    lines:list=field(default_factory=list)
    rows:list=field(default_factory=list)
    def plain(self):return ('【'+self.title+'】\n'+'\n'.join(self.lines))[:1200]
    def markdown(self):
        def clean(text):return str(text).replace('`','').replace('<','＜').replace('>','＞').replace('*','＊')
        return ('## '+clean(self.title)+'\n'+'\n'.join('- '+clean(line) for line in self.lines))[:1200]
    async def send(self,sender):
        from .conversation_events import observe_command

        from .group_growth import take_notice
        note = take_notice()
        reply = GroupReply(self.title, [note, *self.lines], self.rows) if note else self
        plain = reply.plain()
        if self.rows and hasattr(sender, 'send_group_keyboard'):
            result = await sender.send_group_keyboard(reply.markdown(), self.rows, plain)
        elif hasattr(sender, 'send_group_markdown'):
            result = await sender.send_group_markdown(reply.markdown(), plain)
        elif direct := getattr(sender, 'send_group_text', None):
            result = await direct(plain)
        else:
            await sender.send_text(plain)
            result = 'sent'
        if result == 'sent':
            observe_command(plain)
        return result
