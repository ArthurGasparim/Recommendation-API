"""Captura a Figura 2 (tela de catálogo do BookMarket) com os rótulos corrigidos.

Pré-requisitos: API em 127.0.0.1:5000 com os dados carregados, frontend compilado servido em
--frontend, Firefox e Selenium. O usuário 1 é autenticado e as duas seções de recomendação
são acionadas pelo botão "Recomendar para mim".

Uso: python revisao/figuras/figura2.py --frontend http://localhost:3001
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

ROOT = Path(__file__).resolve().parents[2]


def autenticar() -> str:
    corpo = json.dumps({"id": 1, "name": "Arthur", "password": "senha-local-123"}).encode()
    pedido = urllib.request.Request("http://127.0.0.1:5000/createUser", data=corpo,
                                    headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(pedido, timeout=15) as resposta:
        return json.load(resposta)["access_token"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frontend", default="http://localhost:3001")
    parser.add_argument("--saida", type=Path, default=ROOT / "revisao/figuras/figura2.png")
    op = parser.parse_args()

    token = autenticar()
    opcoes = Options()
    opcoes.add_argument("--headless")
    driver = webdriver.Firefox(options=opcoes)
    try:
        driver.set_window_size(1440, 1100)
        driver.get(op.frontend + "/")
        driver.execute_script(
            "sessionStorage.setItem('newUserId', '1');"
            "sessionStorage.setItem('isAdmin', 'false');"
            "sessionStorage.setItem('accessToken', arguments[0]);", token)
        driver.get(op.frontend + "/home")
        espera = WebDriverWait(driver, 60)
        espera.until(EC.presence_of_element_located((By.XPATH, "//*[contains(text(), 'Todos os Livros')]")))
        contar = "return document.querySelectorAll('a[href^=\"/Book/\"]').length;"
        espera.until(lambda d: d.execute_script(contar) > 0)
        antes = driver.execute_script(contar)
        for botao in driver.find_elements(By.XPATH, "//button[contains(text(), 'Recomendar para mim')]"):
            driver.execute_script("arguments[0].click();", botao)
        # Espera as duas listas de recomendação (cinco livros cada) aparecerem.
        espera.until(lambda d: d.execute_script(contar) >= antes + 10)
        time.sleep(5)  # capas carregadas
        driver.execute_script("window.scrollTo(0, 0);")
        op.saida.parent.mkdir(parents=True, exist_ok=True)
        bruta = op.saida.with_name("figura2_pagina_inteira.png")
        driver.get_full_page_screenshot_as_file(str(bruta))
        # Recorte: das duas seções de recomendação até o fim dos cartões colaborativos.
        topo = driver.execute_script(
            "const h=[...document.querySelectorAll('*')].find(e=>e.children.length===0&&"
            "e.textContent.trim()==='Recomendações por conteúdo');"
            "return h.getBoundingClientRect().top + window.scrollY;")
        cartoes = driver.find_elements(By.CSS_SELECTOR, 'a[href^="/Book/"]')
        base = max(c.rect["y"] + c.rect["height"] for c in cartoes)
        from PIL import Image
        with Image.open(bruta) as img:
            direita = max(c.rect["x"] + c.rect["width"] for c in cartoes if c.rect["y"] > topo)
            img.crop((120, int(topo) - 25, int(direita) + 20, int(base) + 20)).save(op.saida)
    finally:
        driver.quit()
    print(op.saida)


if __name__ == "__main__":
    main()
