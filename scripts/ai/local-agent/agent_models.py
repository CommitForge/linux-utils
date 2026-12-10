#!/usr/bin/env python3
"""Reviewed model catalog shared by installation, management and inference checks."""
import argparse
# tag: (Linux digest prefix, estimated download GB, conservative RAM GB, initial context)
CATALOG = {
    'qwen3.6:27b-q4_K_M': ('3a40c32f1450',17,12,65536),
    'qwen3.6:27b-q8_0': ('80152c7d70ac',30,24,65536),
    'qwen3.6:35b-a3b': ('86b2d171ce90',23,20,32768),
    'qwen3-coder-next:q4_K_M': ('ca06e9e4087c',52,40,32768),
    'qwen3.8:27b': ('aaee06c39dcf',18,12,65536),
    'qwen4:35b-a3b-q4_K_M': ('2590105c1e3f',37,28,65536),
}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['list','spec'])
    parser.add_argument('model',nargs='?')
    args=parser.parse_args()
    if args.action=='list':
        for model,profile in CATALOG.items():print(model,*profile,sep='\t')
    elif args.model in CATALOG: print(*CATALOG[args.model][:3])
    else: parser.error('Model is not in the reviewed catalog')


if __name__=='__main__':main()
