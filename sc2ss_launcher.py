"""Entry point of SC2SS.exe (also works as: python sc2ss_launcher.py [--selftest])."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()   # needed if a frozen app ever starts worker processes
    if "--selftest" in sys.argv:
        from sc2ss.selftest import run
        sys.exit(run())
    from sc2ss.gui.app import main
    main()
