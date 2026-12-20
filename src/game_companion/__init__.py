"""Game companion: reads the game's screen, keeps the plan, shows the next step."""


def main() -> None:
    from .cli import main as cli_main

    raise SystemExit(cli_main())
