from pathlib import Path


def test_no_channel_methods_in_runtime():
    for path in Path('botapp').glob('*.py'):
        code = path.read_text()
        for prohibited in ('send_photo(', 'send_video(', 'pin_chat_message(',
                           'unpin_chat_message(', 'edit_message_media(',
                           'delete_message(', 'send_copy(', 'copy_message('):
            assert prohibited not in code, f'{path} uses forbidden Telegram operation'
