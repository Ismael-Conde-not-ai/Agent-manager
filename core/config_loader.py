import json

from core.storage import project_path


def load_agent_config():
    '''
    Lee la configuracion de agente en agent_config.json, lo guarda en config y lo retorna.
    '''
    with open(
        project_path("config", "agent_config.json"), "r", encoding="utf-8"
    ) as file:
        config = json.load(file)

    return config