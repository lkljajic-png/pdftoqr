import sys, json
sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, r'C:\Users\lazar\Documents\pdftoqr')
from app import parse_pdf

orders, err = parse_pdf(r'C:\Users\lazar\Downloads\Nalozi za placanje.pdf')
if err:
    print('GRESKA:', err)
else:
    for i, o in enumerate(orders):
        print(f'=== Nalog {i+1} ===')
        for k, v in o.items():
            print(f'  {k:10}: {v!r}')
        print()
