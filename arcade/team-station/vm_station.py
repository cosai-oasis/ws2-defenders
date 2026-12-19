"""Ubuntu VM operator entry point. No desktop, public port, or automatic inference."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import time

import check_environment
from station import Station, exclusive_json

ROOT = Path(__file__).resolve().parent


def prepare(image):
    if not re.fullmatch(r'ollama/ollama@sha256:[0-9a-f]{64}', image or ''):
        raise ValueError('Supply the approved official Ollama image by SHA-256 digest')
    if any((ROOT/name).exists() for name in ('.env', 'model-pins.json', 'vm-profile.json')):
        raise ValueError('Prepare only a fresh extracted VM kit; preserve existing station state')
    machine = Station(ROOT)
    machine.config = str(ROOT/'compose.vm.yaml')
    machine.ownership('Start')
    with os.fdopen(os.open(ROOT/'.env', os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), 'w', encoding='utf-8', newline='') as output:
        output.write('ARCADE_GATEWAY_TOKEN='+secrets.token_hex(32)+'\nWEBUI_SECRET_KEY='+secrets.token_hex(32)+'\nARCADE_OLLAMA_IMAGE='+image+'\n')
    exclusive_json(ROOT/'vm-profile.json', {'schema':'arcade-vm-profile/1', 'ollama_image':image})
    return 'VM profile prepared. No images started or model calls made.'


def model_service():
    if not (ROOT/'vm-profile.json').is_file(): raise ValueError('Prepare a fresh VM profile first')
    machine = Station(ROOT)
    machine.ownership('Start')
    machine.command('compose','-p',machine.project,'-f',machine.config,'up','-d','ollama',timeout=3600)
    for attempt in range(30):
        try: return check_environment.host_metadata()
        except OSError:
            if attempt == 29: raise ValueError('Ollama container is not ready; inspect Docker logs')
            time.sleep(1)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['prepare','models','profile','safe','check','live','stop'])
    parser.add_argument('--image'); parser.add_argument('--chat'); parser.add_argument('--embedding'); parser.add_argument('--context',type=int)
    args=parser.parse_args()
    if args.action=='prepare': result=prepare(args.image)
    elif args.action=='models': result=model_service()
    elif args.action=='check': result=check_environment.check()
    elif args.action=='stop': result=Station(ROOT).stop()
    elif args.action=='profile': result=Station(ROOT).initialize(args.chat,args.embedding,args.context)
    else:
        live=args.action=='live'
        if live and input('Owner: type START LIVE: ')!='START LIVE': raise ValueError('LIVE was not confirmed')
        model_service()
        result=Station(ROOT).start(live,'START LIVE' if live else '')
    print(json.dumps(result,indent=2))


if __name__=='__main__': main()
