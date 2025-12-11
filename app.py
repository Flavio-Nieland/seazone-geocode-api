#!/usr/bin/env python3
"""
API de Geocodificação para Seazone
Endpoint público para converter endereços em coordenadas
"""

from flask import Flask, request, jsonify
from flask_cors import CORS
from functools import lru_cache
import re
import time
import os
from geopy.geocoders import Nominatim
from geopy.exc import GeocoderTimedOut, GeocoderServiceError
from dotenv import load_dotenv

# Carregar variáveis de ambiente
load_dotenv()

# Configurações
DEBUG = os.getenv('DEBUG', 'False').lower() == 'true'
PORT = int(os.getenv('PORT', 5000))

# Inicializar Flask
app = Flask(__name__)
CORS(app)  # Permite chamadas de qualquer origem

# Cache para resultados (evita consultas repetidas)
cache = {}

# Rate limiting simples
request_counts = {}
RATE_LIMIT = 100  # 100 requisições por IP por hora

def limpar_endereco(endereco):
    """Limpa e normaliza o endereço"""
    endereco = str(endereco).strip()
    endereco = re.sub(r'\s+', ' ', endereco)
    
    substituicoes = {
        r'\bAv\.\b': 'Avenida',
        r'\bR\.\b': 'Rua',
        r'\bAl\.\b': 'Alameda',
        r'\bPr\.\b': 'Praça',
        r'\bDr\.\b': 'Doutor',
        r'\bProf\.\b': 'Professor',
        r'\bAp\.\b': 'Apartamento',
        r'\bApt\.\b': 'Apartamento',
        r'\bSl\.\b': 'Sala',
        r'\bSala\s+\d+\b': '',
        r'\bApto\s+\d+\b': '',
        r'\bCasa\s+\w+\b': '',
    }
    
    for padrao, substituicao in substituicoes.items():
        endereco = re.sub(padrao, substituicao, endereco, flags=re.IGNORECASE)
    
    return endereco.strip()

def extrair_partes_endereco(endereco):
    """Extrai as partes importantes do endereço"""
    partes = {
        'logradouro': '',
        'numero': '',
        'complemento': '',
        'bairro': '',
        'cidade': '',
        'estado': '',
        'cep': ''
    }
    
    # Encontrar CEP
    cep_match = re.search(r'(\d{5}-?\d{3})', endereco)
    if cep_match:
        partes['cep'] = cep_match.group(1)
        endereco = endereco.replace(partes['cep'], '').strip()
    
    # Encontrar estado
    estado_match = re.search(r'([A-Z]{2})(?:\s*,|$)', endereco)
    if estado_match:
        partes['estado'] = estado_match.group(1)
        endereco = endereco.replace(partes['estado'], '').strip()
    
    partes_virgula = [p.strip() for p in endereco.split(',')]
    
    if len(partes_virgula) > 0:
        primeira_parte = partes_virgula[0]
        numero_match = re.search(r'(\d+[\s\-]*(até\s*\d+)?)', primeira_parte)
        if numero_match:
            partes['numero'] = numero_match.group(1).strip()
            primeira_parte = re.sub(r'\s*\d+[\s\-]*(até\s*\d+)?\s*', ' ', primeira_parte).strip()
        partes['logradouro'] = primeira_parte
    
    if len(partes_virgula) > 1:
        for parte in partes_virgula[1:]:
            parte = parte.strip()
            parte = re.sub(r'^\-\s*', '', parte)
            
            if ' - ' in parte:
                subpartes = parte.split(' - ')
                for subparte in subpartes:
                    subparte = subparte.strip()
                    if not any(palavra in subparte.lower() for palavra in ['apt', 'apartamento', 'sala', 'sl', 'casa', 'house', 'bloco', 'torre']):
                        partes['bairro'] = subparte
                    else:
                        partes['complemento'] = subparte
            else:
                if partes['cidade'] and not partes['bairro']:
                    partes['bairro'] = parte
                elif not partes['cidade']:
                    partes['cidade'] = parte
    
    if not partes['cidade'] and len(partes_virgula) > 1:
        for i in range(len(partes_virgula) - 1, 0, -1):
            parte = partes_virgula[i].strip()
            if parte and not re.match(r'^\d', parte):
                partes['cidade'] = parte
                break
    
    return partes

def gerar_variacoes_endereco(endereco):
    """Gera múltiplas variações de um endereço"""
    endereco_limpo = limpar_endereco(endereco)
    partes = extrair_partes_endereco(endereco_limpo)
    
    variacoes = []
    
    # Variação 1: Endereço completo sem CEP
    variacoes.append(re.sub(r',?\s*\d{5}-?\d{3}', '', endereco_limpo).strip())
    
    # Variação 2: Logradouro + número + bairro + cidade + estado
    if partes['logradouro'] and partes['numero'] and partes['cidade'] and partes['estado']:
        partes_endereco = [partes['logradouro'], partes['numero']]
        if partes['bairro']:
            partes_endereco.append(partes['bairro'])
        partes_endereco.extend([partes['cidade'], partes['estado']])
        variacoes.append(', '.join(filter(None, partes_endereco)))
    
    # Variação 3: Logradouro + número + cidade + estado
    if partes['logradouro'] and partes['numero'] and partes['cidade'] and partes['estado']:
        variacoes.append(f"{partes['logradouro']}, {partes['numero']}, {partes['cidade']}, {partes['estado']}")
    
    # Variação 4: Logradouro + cidade + estado
    if partes['logradouro'] and partes['cidade'] and partes['estado']:
        variacoes.append(f"{partes['logradouro']}, {partes['cidade']}, {partes['estado']}")
    
    # Variação 5: Apenas logradouro e cidade
    if partes['logradouro'] and partes['cidade']:
        variacoes.append(f"{partes['logradouro']}, {partes['cidade']}")
    
    # Variação 6: Sem complementos
    sem_complemento = re.sub(r'\s*-\s*(apt|apartamento|sala|sl|casa|house|bloco|torre).*', '', endereco_limpo, flags=re.IGNORECASE)
    if sem_complemento != endereco_limpo:
        variacoes.append(sem_complemento.strip())
    
    # Remover duplicatas
    variacoes_unicas = []
    for var in variacoes:
        if var and var not in variacoes_unicas and len(var) > 10:
            variacoes_unicas.append(var)
    
    return variacoes_unicas

def geocodificar_com_variacoes(endereco, user_agent="geocoder-api-seazone"):
    """Geocodifica um endereço usando várias variações"""
    geolocador = Nominatim(
        user_agent=user_agent,
        timeout=10,
        scheme='https'
    )
    
    variacoes = gerar_variacoes_endereco(endereco)
    
    melhor_resultado = None
    
    for variacao in variacoes:
        for tentativa in range(3):
            try:
                localizacao = geolocador.geocode(variacao, exactly_one=True, language='pt-BR')
                
                if localizacao:
                    resultado = {
                        "sucesso": True,
                        "endereco_original": endereco,
                        "variacao_usada": variacao,
                        "endereco_encontrado": localizacao.address,
                        "latitude": localizacao.latitude,
                        "longitude": localizacao.longitude,
                        "raw": localizacao.raw
                    }
                    
                    # Sistema de qualidade
                    qualidade = 0
                    if any(palavra.lower() in localizacao.address.lower() for palavra in ["Salvador", "Florianópolis", "Balneário Camboriú"]):
                        qualidade += 2
                    if "BA" in endereco.upper() and "Bahia" in localizacao.address:
                        qualidade += 1
                    elif "SC" in endereco.upper() and "Santa Catarina" in localizacao.address:
                        qualidade += 1
                    
                    resultado["qualidade"] = qualidade
                    
                    if qualidade >= 2:
                        return resultado
                    
                    if melhor_resultado is None or qualidade > melhor_resultado.get("qualidade", 0):
                        melhor_resultado = resultado
                
                break
                
            except (GeocoderTimedOut, GeocoderServiceError):
                if tentativa == 2:
                    continue
                time.sleep(1)
                continue
    
    if melhor_resultado:
        return melhor_resultado
    
    return {
        "sucesso": False,
        "erro": "Endereço não encontrado",
        "endereco_original": endereco,
        "variacoes_tentadas": variacoes
    }

# Middleware para rate limiting simples
@app.before_request
def check_rate_limit():
    if request.endpoint in ['geocode', 'geocode_post']:
        client_ip = request.remote_addr
        current_time = int(time.time())
        
        if client_ip not in request_counts:
            request_counts[client_ip] = {'count': 1, 'timestamp': current_time}
        else:
            if current_time - request_counts[client_ip]['timestamp'] > 3600:
                # Reset após 1 hora
                request_counts[client_ip] = {'count': 1, 'timestamp': current_time}
            else:
                request_counts[client_ip]['count'] += 1
                if request_counts[client_ip]['count'] > RATE_LIMIT:
                    return jsonify({
                        "success": False,
                        "error": "Rate limit exceeded. Max 100 requests per hour."
                    }), 429

# Rotas da API
@app.route('/')
def home():
    return jsonify({
        "api": "Geocoding API",
        "version": "1.0.0",
        "endpoints": {
            "geocode": "/geocode?address=ENDEREÇO",
            "health": "/health",
            "status": "/status"
        },
        "documentation": "Envie um endereço para obter coordenadas"
    })

@app.route('/health')
def health():
    return jsonify({"status": "healthy", "timestamp": int(time.time())})

@app.route('/status')
def status():
    return jsonify({
        "status": "online",
        "cache_size": len(cache),
        "requests_last_hour": len(request_counts),
        "rate_limit": RATE_LIMIT
    })

@app.route('/geocode', methods=['GET'])
def geocode():
    """Endpoint GET para geocodificação"""
    address = request.args.get('address', '').strip()
    
    if not address:
        return jsonify({
            "success": False,
            "error": "Parâmetro 'address' é obrigatório"
        }), 400
    
    # Verificar cache
    cache_key = f"geocode:{address}"
    if cache_key in cache:
        cached_result = cache[cache_key]
        cached_result["cached"] = True
        return jsonify(cached_result)
    
    # Geocodificar
    user_agent = "seazone-geocoder-api/1.0"
    resultado = geocodificar_com_variacoes(address, user_agent)
    
    if resultado.get("sucesso"):
        response = {
            "success": True,
            "address_input": resultado["endereco_original"],
            "address_found": resultado["endereco_encontrado"],
            "variation_used": resultado["variacao_usada"],
            "lat": resultado["latitude"],
            "lon": resultado["longitude"],
            "quality_score": resultado.get("qualidade", 0)
        }
        # Armazenar em cache por 24 horas
        cache[cache_key] = response
    else:
        response = {
            "success": False,
            "error": resultado.get("erro", "Erro desconhecido"),
            "address": resultado.get("endereco_original", address),
            "variations_tried": resultado.get("variacoes_tentadas", [])
        }
    
    return jsonify(response)

@app.route('/geocode', methods=['POST'])
def geocode_post():
    """Endpoint POST para geocodificação (aceita JSON)"""
    if not request.is_json:
        return jsonify({
            "success": False,
            "error": "Content-Type deve ser application/json"
        }), 400
    
    data = request.get_json()
    address = data.get('address', '').strip()
    
    if not address:
        return jsonify({
            "success": False,
            "error": "Campo 'address' é obrigatório no JSON"
        }), 400
    
    # Verificar cache
    cache_key = f"geocode:{address}"
    if cache_key in cache:
        cached_result = cache[cache_key]
        cached_result["cached"] = True
        return jsonify(cached_result)
    
    # Geocodificar
    user_agent = "seazone-geocoder-api/1.0"
    resultado = geocodificar_com_variacoes(address, user_agent)
    
    if resultado.get("sucesso"):
        response = {
            "success": True,
            "address_input": resultado["endereco_original"],
            "address_found": resultado["endereco_encontrado"],
            "variation_used": resultado["variacao_usada"],
            "lat": resultado["latitude"],
            "lon": resultado["longitude"],
            "quality_score": resultado.get("qualidade", 0)
        }
        # Armazenar em cache por 24 horas
        cache[cache_key] = response
    else:
        response = {
            "success": False,
            "error": resultado.get("erro", "Erro desconhecido"),
            "address": resultado.get("endereco_original", address),
            "variations_tried": resultado.get("variacoes_tentadas", [])
        }
    
    return jsonify(response)

# Tratamento de erros
@app.errorhandler(404)
def not_found(e):
    return jsonify({"success": False, "error": "Endpoint não encontrado"}), 404

@app.errorhandler(500)
def server_error(e):
    return jsonify({"success": False, "error": "Erro interno do servidor"}), 500

if __name__ == '__main__':
    print(f"🚀 API de Geocodificação iniciando...")
    print(f"📡 URL local: http://localhost:{PORT}")
    print(f"🌐 Endpoints disponíveis:")
    print(f"   GET  /geocode?address=ENDEREÇO")
    print(f"   POST /geocode (com JSON)")
    print(f"   GET  /health")
    print(f"   GET  /status")
    app.run(host='0.0.0.0', port=PORT, debug=DEBUG)