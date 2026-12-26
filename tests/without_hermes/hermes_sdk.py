"""A stand-in for the parts of Hermes's plugin SDK that the plugin declares itself with, so that the tests
run without Hermes. tests/real_hermes.py uses the real one."""


class Plugin:
    def __init__(self):
        self.commands = {}
        self.options = {}

    def setup(self, function):
        self.set_up = function
        return function

    def command(self, name, description="", **options):
        def keep(function):
            self.commands[name] = function
            self.options[name] = options
            return function
        return keep
