"""アプリの公開アクションのみをWebViewへ露出し、内部状態や.NETネイティブオブジェクトを隠蔽するブリッジ。"""
class Bridge:
    METHODS = (
        'get_initial_state', 'get_locale', 'ui_event', 'quit_app', 'get_cache_stats',
        'begin_operation', 'operation_status', 'cancel_refresh', 'get_artwork',
        'list_screenshots', 'queue_thumbnails', 'get_memories', 'toggle_favorite',
        'set_language', 'set_theme', 'set_shot_density', 'set_favorite_first',
        'set_streamer_mode', 'set_game_hidden',
        'check_updates', 'update_status', 'install_update', 'open_release_notes',
        'set_account', 'choose_steam_folder', 'redetect_steam',
        'add_screenshot_folder', 'remove_screenshot_folder', 'delete_images',
        'open_folder', 'open_image', 'reveal_image', 'copy_image', 'open_data_folder',
        'open_logs_folder', 'open_external_url',
    )

    def __init__(self, api):
        self._api = api

    def __dir__(self):
        return list(self.METHODS)

    def __getattr__(self, name):
        if name in self.METHODS:
            return getattr(self._api, name)
        raise AttributeError(name)
