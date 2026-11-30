"""Integration sketch: adapt to the existing Telegram transport and owner gate.
No tokens, no side effects on import, no independent bot/polling process.
"""
from render_widgets import widget

async def send_widget(client, token, chat_id, components, caption, *, thread_id=None, reply_markup=None):
    # Caller must authorize owner/private chat and validate all payloads first.
    if not caption or len(caption.encode('utf-16-le')) // 2 > 1024:
        raise ValueError('caption outside conservative size limit; use text fallback')
    body = {'chat_id':chat_id, 'html':widget(components), 'caption':caption,
            'protect_content':True, 'allow_queries':False, 'is_shared':False}
    if thread_id is not None: body['message_thread_id']=thread_id
    if reply_markup is not None: body['reply_markup']=reply_markup
    # Never log the token-bearing URL or raw request/response. A timeout is
    # ambiguous delivery; do not blindly retry and duplicate the message.
    try:
        response = await client.post(f'https://api.telegram.org/bot{token}/sendWidget', json=body, timeout=15)
        data = response.json()
    except Exception:
        return {'status':'unknown'}
    if isinstance(data,dict) and data.get('ok') is True:
        return {'status':'sent','message_id':data['result']['message_id']}
    if isinstance(data,dict) and data.get('ok') is False and response.status_code in (400,404):
        return {'status':'rejected'}  # caller may safely choose native text fallback
    return {'status':'unknown'}
