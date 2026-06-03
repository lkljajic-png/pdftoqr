import pdfplumber, sys

sys.stdout.reconfigure(encoding='utf-8')

with pdfplumber.open(r'C:\Users\lazar\Downloads\Nalozi za placanje.pdf') as pdf:
    for pi, page in enumerate(pdf.pages):
        print(f'=== PAGE {pi} ===')
        text = page.extract_text(x_tolerance=3, y_tolerance=3)
        for i, line in enumerate(text.split('\n')):
            print(f'{i:3}: {repr(line)}')
        print()
