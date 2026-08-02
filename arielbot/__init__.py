import click
import json
from os import mkdir, path
import dotenv
import nonebot
from arielbot.paths import data_path


env = {
    'DRIVER': '~fastapi',
    'SUPERUSERS': [],
    'HOST': "127.0.0.1",
    'PORT': 12315,
    'COMMAND_START': ["/"]
}


@click.group()
def main():
    pass


@click.command()
def run():
    create_config()
    create_plugins_dir()
    from .bot import app
    nonebot.run(app=app)


main.add_command(run)


def create_config():
    env_file_path = data_path(".env.prod")
    if not path.exists(env_file_path):
        for key, value in env.items():
            if isinstance(value, (list, dict)):
                formatted = json.dumps(value, ensure_ascii=False)
            else:
                formatted = str(value).replace(' ', '')
            dotenv.set_key(
                env_file_path,
                key,
                formatted,
                quote_mode="never"
            )


def create_plugins_dir():
    plugins_dir_path = data_path("plugins")
    if not path.exists(plugins_dir_path):
        mkdir(plugins_dir_path)
    