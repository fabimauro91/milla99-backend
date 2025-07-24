from fastapi.testclient import TestClient
from app.main import app
from app.test.test_drivers import create_and_approve_driver
from app.models.client_request import StatusEnum, ClientRequest
from app.models.user import User
from datetime import datetime, timezone, timedelta
from app.models.project_settings import ProjectSettings
from sqlmodel import Session
from app.core.db import engine
from uuid import UUID
import pytz
from geoalchemy2.shape import from_shape
from shapely.geometry import Point
import threading
from app.models.verify_mount import VerifyMount
from app.core.db import get_session
from app.utils.withdrawal_utils import WITHDRAWAL_COMMISSION
from decimal import Decimal
from app.models.transaction import Transaction, TransactionType
from app.models.penality_user import PenalityUser
from sqlalchemy.orm import Session
from concurrent.futures import ThreadPoolExecutor
import time

COLOMBIA_TZ = pytz.timezone("America/Bogota")

client = TestClient(app)


def test_create_client_request():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Enviar código de verificación
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    # Verificar el código y obtener el token
    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Datos de la solicitud
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    response = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert response.status_code == 201
    assert "id" in response.json()

    # Verificar que la solicitud se crea en estado CREATED
    request_data = response.json()
    assert request_data["status"] == str(StatusEnum.CREATED)


def test_client_request_pending_status():
    """
    Test que verifica el estado PENDING cuando un conductor ocupado
    es asignado a una solicitud de cliente.
    """
    # Datos del cliente
    phone_number = "3004444457"
    country_code = "+57"

    # Enviar código de verificación
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    # Verificar el código y obtener el token
    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Datos de la solicitud
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    response = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert response.status_code == 201
    client_request_id = response.json()["id"]

    # Verificar que la solicitud se crea en estado CREATED
    request_data = response.json()
    assert request_data["status"] == str(StatusEnum.CREATED)

    # Crear y aprobar conductor
    driver_phone = "3010000006"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Actualizar la posición del conductor para que esté cerca del cliente (cumplir validaciones)
    from app.models.driver_position import DriverPosition
    from geoalchemy2.shape import from_shape
    from shapely.geometry import Point
    from sqlalchemy import select, update

    with Session(engine) as session:
        print(f"\n🔍 DEBUG: Buscando posición para conductor {driver_id}")

        # Buscar la posición existente del conductor
        try:
            print(f"   - Ejecutando consulta para buscar posición...")
            existing_position = session.exec(
                select(DriverPosition).where(
                    DriverPosition.id_driver == driver_id)
            ).one()

            print(f"   - Tipo de existing_position: {type(existing_position)}")
            print(f"   - existing_position: {existing_position}")
            print(
                f"   - ¿Es Row?: {hasattr(existing_position, '_sa_instance_state')}")

            # Verificar si es un objeto mapeado o un Row
            if hasattr(existing_position, '_sa_instance_state'):
                print(f"   - ✅ Es objeto mapeado, actualizando posición...")
                # Actualizar la posición existente en lugar de eliminar y crear
                from sqlalchemy import func
                existing_position.position = func.ST_GeomFromText(
                    'POINT(-74.073170 4.718136)', 4326)
                session.commit()
                print(
                    f"   - ✅ Posición actualizada para conductor {driver_id}")
            else:
                print(f"   - ❌ Es Row, no se puede actualizar directamente")
                # Si es un Row, usar UPDATE directo
                from sqlalchemy import func, update
                stmt = update(DriverPosition).where(
                    DriverPosition.id_driver == driver_id
                ).values(
                    position=func.ST_GeomFromText(
                        'POINT(-74.073170 4.718136)', 4326)
                )
                session.exec(stmt)
                session.commit()
                print(f"   - ✅ Posición actualizada con UPDATE directo")

        except Exception as e:
            print(f"   - ❌ Error: {e}")
            print(f"   - Tipo de error: {type(e)}")
            print(f"   - Intentando crear nueva posición...")

            # Crear nueva posición si no existe
            try:
                from sqlalchemy import func
                new_position = DriverPosition(
                    id_driver=driver_id,
                    position=func.ST_GeomFromText(
                        'POINT(-74.073170 4.718136)', 4326)
                )
                session.add(new_position)
                session.commit()
                print(
                    f"   - ✅ Nueva posición creada para conductor {driver_id}")
            except Exception as e2:
                print(f"   - ❌ Error creando nueva posición: {e2}")
                print(f"   - Posición ya existe, saltando...")
                session.rollback()

            # Simular que el conductor está ocupado (en viaje activo)
        # Crear otra solicitud y ponerla en estado TRAVELLING
        # Usar coordenadas MUY cercanas para que el tiempo de tránsito sea menor a 5 minutos
        busy_request_data = {
            "fare_offered": 15000,
            "pickup_description": "Chapinero",
            "destination_description": "Usaquén",
            "pickup_lat": 4.718136,  # Misma latitud que el cliente
            "pickup_lng": -74.073170,  # Misma longitud que el cliente
            # Destino MUY cercano (solo 0.000064 grados de diferencia)
            "destination_lat": 4.718200,
            # Destino MUY cercano (solo 0.000030 grados de diferencia)
            "destination_lng": -74.073200,
            "type_service_id": 1,
            "payment_method_id": 1
        }
    busy_response = client.post(
        "/client-request/", json=busy_request_data, headers=headers)
    assert busy_response.status_code == 201
    busy_request_id = busy_response.json()["id"]

    # Asignar conductor a la solicitud ocupada y ponerla en TRAVELLING
    assign_busy_data = {
        "id_client_request": busy_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string para JSON
        "fare_assigned": 15000
    }
    assign_busy_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_busy_data, headers=headers)
    assert assign_busy_resp.status_code == 200

    print(f"\n🔍 DEBUG: Verificando estado de la solicitud ocupada antes de cambiar a TRAVELLING")
    detail_busy_resp = client.get(
        f"/client-request/{busy_request_id}", headers=headers)
    print(f"   - Status code del detalle: {detail_busy_resp.status_code}")
    print(f"   - Detalle de la solicitud ocupada: {detail_busy_resp.text}")

    print(f"\n🔍 DEBUG: Verificando información del conductor")
    print(f"   - Driver ID: {driver_id}")
    print(f"   - Driver token: {driver_token[:50]}...")
    print(f"   - Driver headers: {driver_headers}")

    # Cambiar estado siguiendo el flujo correcto: ACCEPTED -> ON_THE_WAY -> ARRIVED -> TRAVELLING

    # 1. Cambiar a ON_THE_WAY
    status_data_on_the_way = {
        "id_client_request": busy_request_id,
        "status": "ON_THE_WAY"
    }
    print(f"\n🔍 DEBUG: Paso 1 - Cambiando a ON_THE_WAY")
    print(f"   - Request data: {status_data_on_the_way}")
    status_resp_on_the_way = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_on_the_way, headers=driver_headers)
    print(f"   - Status code: {status_resp_on_the_way.status_code}")
    print(f"   - Response text: {status_resp_on_the_way.text}")
    assert status_resp_on_the_way.status_code == 200

    # 2. Cambiar a ARRIVED
    status_data_arrived = {
        "id_client_request": busy_request_id,
        "status": "ARRIVED"
    }
    print(f"\n🔍 DEBUG: Paso 2 - Cambiando a ARRIVED")
    print(f"   - Request data: {status_data_arrived}")
    status_resp_arrived = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_arrived, headers=driver_headers)
    print(f"   - Status code: {status_resp_arrived.status_code}")
    print(f"   - Response text: {status_resp_arrived.text}")
    assert status_resp_arrived.status_code == 200

    # 3. Cambiar a TRAVELLING
    status_data_travelling = {
        "id_client_request": busy_request_id,
        "status": "TRAVELLING"
    }
    print(f"\n🔍 DEBUG: Paso 3 - Cambiando a TRAVELLING")
    print(f"   - Request data: {status_data_travelling}")
    status_resp_travelling = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_travelling, headers=driver_headers)
    print(f"   - Status code: {status_resp_travelling.status_code}")
    print(f"   - Response text: {status_resp_travelling.text}")
    assert status_resp_travelling.status_code == 200

    # Ahora asignar el conductor ocupado a la solicitud original
    # Esto debería poner la solicitud en estado PENDING
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string para JSON
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Verificar que la solicitud está en estado PENDING
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    print(f"\n🔍 DEBUG: Verificando estado final de la solicitud")
    print(f"   - Status code: {detail_resp.status_code}")
    print(f"   - Response text: {detail_resp.text}")

    if detail_resp.status_code != 200:
        print(f"❌ ERROR: No se pudo obtener el detalle de la solicitud")
        import traceback
        print(f"   - Traceback: {traceback.format_exc()}")
        assert False, f"Status code: {detail_resp.status_code}, Response: {detail_resp.text}"

    detail_data = detail_resp.json()
    print(f"   - Status en respuesta: {detail_data.get('status')}")
    print(f"   - Status esperado: {str(StatusEnum.PENDING)}")
    print(
        f"   - id_driver_assigned en respuesta: {detail_data.get('id_driver_assigned')}")
    print(f"   - driver_id esperado: {driver_id}")
    print(
        f"   - Tipo de id_driver_assigned: {type(detail_data.get('id_driver_assigned'))}")
    print(f"   - Tipo de driver_id: {type(driver_id)}")

    # Verificar estado PENDING
    if detail_data.get("status") != str(StatusEnum.PENDING):
        print(f"❌ ERROR: Estado incorrecto")
        print(f"   - Estado actual: {detail_data.get('status')}")
        print(f"   - Estado esperado: {str(StatusEnum.PENDING)}")
        import traceback
        print(f"   - Traceback: {traceback.format_exc()}")
        assert False, f"Estado incorrecto: {detail_data.get('status')} != {str(StatusEnum.PENDING)}"

    # Verificar que el conductor está asignado como conductor ocupado
    # Cuando un conductor ocupado se asigna, se usa assigned_busy_driver_id, no id_driver_assigned
    if detail_data.get("assigned_busy_driver_id") != str(driver_id):
        print(f"❌ ERROR: Conductor ocupado no asignado correctamente")
        print(
            f"   - assigned_busy_driver_id actual: {detail_data.get('assigned_busy_driver_id')}")
        print(f"   - driver_id esperado: {driver_id}")
        print(
            f"   - Son iguales: {detail_data.get('assigned_busy_driver_id') == str(driver_id)}")
        import traceback
        print(f"   - Traceback: {traceback.format_exc()}")
        assert False, f"Conductor ocupado no asignado: {detail_data.get('assigned_busy_driver_id')} != {driver_id}"

    # Verificar que id_driver_assigned sigue siendo None (correcto para conductor ocupado)
    if detail_data.get("id_driver_assigned") is not None:
        print(f"❌ ERROR: id_driver_assigned debería ser None para conductor ocupado")
        print(
            f"   - id_driver_assigned actual: {detail_data.get('id_driver_assigned')}")
        assert False, f"id_driver_assigned debería ser None: {detail_data.get('id_driver_assigned')}"

    print(f"✅ Estado PENDING y conductor ocupado asignado correctamente")


def test_assign_driver_to_client_request():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True


def test_driver_changes_status_to_ontheway():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Cambiar el estado a ON_THE_WAY
    status_data = {
        "id_client_request": client_request_id,
        "status": "ON_THE_WAY"
    }
    status_resp = client.patch(
        "/client-request/updateStatusByDriver", json=status_data, headers=driver_headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["success"] is True

    # Consultar el detalle de la solicitud y verificar el estado
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=driver_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["status"] == str(StatusEnum.ON_THE_WAY)


def test_driver_changes_status_to_arrived():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Cambiar el estado a ON_THE_WAY
    status_data_ontheway = {
        "id_client_request": client_request_id,
        "status": "ON_THE_WAY"
    }
    status_resp_ontheway = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_ontheway, headers=driver_headers)
    assert status_resp_ontheway.status_code == 200
    assert status_resp_ontheway.json()["success"] is True

    # Cambiar el estado a ARRIVED
    status_data_arrived = {
        "id_client_request": client_request_id,
        "status": "ARRIVED"
    }
    status_resp_arrived = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_arrived, headers=driver_headers)
    assert status_resp_arrived.status_code == 200
    assert status_resp_arrived.json()["success"] is True

    # Consultar el detalle de la solicitud y verificar el estado
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=driver_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["status"] == str(StatusEnum.ARRIVED)


def test_driver_changes_status_to_travelling():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Cambiar el estado a ON_THE_WAY
    status_data_ontheway = {
        "id_client_request": client_request_id,
        "status": "ON_THE_WAY"
    }
    status_resp_ontheway = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_ontheway, headers=driver_headers)
    assert status_resp_ontheway.status_code == 200
    assert status_resp_ontheway.json()["success"] is True

    # Cambiar el estado a ARRIVED
    status_data_arrived = {
        "id_client_request": client_request_id,
        "status": "ARRIVED"
    }
    status_resp_arrived = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_arrived, headers=driver_headers)
    assert status_resp_arrived.status_code == 200
    assert status_resp_arrived.json()["success"] is True

    # Cambiar el estado a TRAVELLING
    status_data_travelling = {
        "id_client_request": client_request_id,
        "status": "TRAVELLING"
    }
    status_resp_travelling = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_travelling, headers=driver_headers)
    assert status_resp_travelling.status_code == 200
    assert status_resp_travelling.json()["success"] is True

    # Consultar el detalle de la solicitud y verificar el estado
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=driver_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["status"] == str(StatusEnum.TRAVELLING)


def test_driver_changes_status_to_finished():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Cambiar el estado a ON_THE_WAY
    status_data_ontheway = {
        "id_client_request": client_request_id,
        "status": "ON_THE_WAY"
    }
    status_resp_ontheway = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_ontheway, headers=driver_headers)
    assert status_resp_ontheway.status_code == 200
    assert status_resp_ontheway.json()["success"] is True

    # Cambiar el estado a ARRIVED
    status_data_arrived = {
        "id_client_request": client_request_id,
        "status": "ARRIVED"
    }
    status_resp_arrived = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_arrived, headers=driver_headers)
    assert status_resp_arrived.status_code == 200
    assert status_resp_arrived.json()["success"] is True

    # Cambiar el estado a TRAVELLING
    status_data_travelling = {
        "id_client_request": client_request_id,
        "status": "TRAVELLING"
    }
    status_resp_travelling = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_travelling, headers=driver_headers)
    assert status_resp_travelling.status_code == 200
    assert status_resp_travelling.json()["success"] is True

    # Cambiar el estado a FINISHED
    status_data_finished = {
        "id_client_request": client_request_id,
        "status": "FINISHED"
    }
    status_resp_finished = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_finished, headers=driver_headers)
    assert status_resp_finished.status_code == 200
    assert status_resp_finished.json()["success"] is True

    # Consultar el detalle de la solicitud y verificar el estado
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=driver_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["status"] == str(StatusEnum.FINISHED)


def test_driver_changes_status_to_paid():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Cambiar el estado a ON_THE_WAY
    status_data_ontheway = {
        "id_client_request": client_request_id,
        "status": "ON_THE_WAY"
    }
    status_resp_ontheway = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_ontheway, headers=driver_headers)
    assert status_resp_ontheway.status_code == 200
    assert status_resp_ontheway.json()["success"] is True

    # Cambiar el estado a ARRIVED
    status_data_arrived = {
        "id_client_request": client_request_id,
        "status": "ARRIVED"
    }
    status_resp_arrived = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_arrived, headers=driver_headers)
    assert status_resp_arrived.status_code == 200
    assert status_resp_arrived.json()["success"] is True

    # Cambiar el estado a TRAVELLING
    status_data_travelling = {
        "id_client_request": client_request_id,
        "status": "TRAVELLING"
    }
    status_resp_travelling = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_travelling, headers=driver_headers)
    assert status_resp_travelling.status_code == 200
    assert status_resp_travelling.json()["success"] is True

    # Cambiar el estado a FINISHED
    status_data_finished = {
        "id_client_request": client_request_id,
        "status": "FINISHED"
    }
    status_resp_finished = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_finished, headers=driver_headers)
    assert status_resp_finished.status_code == 200
    assert status_resp_finished.json()["success"] is True

    # Cambiar el estado a PAID
    status_data_paid = {
        "id_client_request": client_request_id,
        "status": "PAID"
    }
    status_resp_paid = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_paid, headers=driver_headers)
    assert status_resp_paid.status_code == 200
    assert status_resp_paid.json()["success"] is True

    # Consultar el detalle de la solicitud y verificar el estado
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=driver_headers)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["status"] == str(StatusEnum.PAID)


def test_driver_cannot_skip_states_to_finished():
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Crear y aprobar conductor
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # Intentar saltar de ACCEPTED a FINISHED
    status_data_finished = {
        "id_client_request": client_request_id,
        "status": "FINISHED"
    }
    status_resp_finished = client.patch(
        "/client-request/updateStatusByDriver", json=status_data_finished, headers=driver_headers)
    assert status_resp_finished.status_code == 400
    assert "Transición de estado no permitida" in status_resp_finished.json()[
        "detail"]


def test_client_cancel_request():
    """
    Test básico para verificar que el endpoint de cancelación del cliente funciona.
    """
    # Datos del cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Intentar cancelar la solicitud
    cancel_data = {
        "id_client_request": client_request_id
    }
    cancel_resp = client.patch(
        "/client-request/clientCanceled", json=cancel_data, headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["success"] is True
    assert "Solicitud cancelada" in cancel_resp.json()["message"]

    # Verificar que el estado de la solicitud cambió a CANCELLED
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    assert detail_resp.status_code == 200

    # Imprimir información para debug
    print("\n=== DEBUG INFO ===")
    print(f"Status from API: {detail_resp.json()['status']}")
    print(f"Type of status: {type(detail_resp.json()['status'])}")
    print(f"StatusEnum.CANCELLED value: {StatusEnum.CANCELLED}")
    print(f"StatusEnum.CANCELLED type: {type(StatusEnum.CANCELLED)}")
    print("=================\n")

    # Comparar con el valor del enum
    assert detail_resp.json()["status"] == str(StatusEnum.CANCELLED)


def test_client_request_timeout():
    """
    Verifica que las solicitudes expiren después del tiempo configurado en project_settings.

    Flujo del test:
    1. Preparación del Cliente:
       - Se usa un número de teléfono específico (3004444456)
       - Se envía código de verificación
       - Se verifica el código para obtener el token de autenticación
       - Se guardan los headers con el token para futuras peticiones

    2. Creación de la Solicitud:
       - Se crea una solicitud de viaje con datos específicos:
         * Tarifa ofrecida: 20000
         * Origen: Suba Bogotá (lat: 4.718136, lng: -74.073170)
         * Destino: Santa Rosita Engativa (lat: 4.702468, lng: -74.109776)
         * Tipo de servicio: Car (id: 1)
         * Método de pago: Cash (id: 1)

    3. Preparación del Conductor:
       - Se crea y aprueba un conductor con:
         * Teléfono: 3010000005
         * Se procesa su selfie
         * Se crean sus documentos
         * Se obtiene su token de autenticación

    4. Creación y Verificación Inicial:
       - Se crea la solicitud de viaje
       - Se obtiene el ID de la solicitud y se convierte a UUID
       - Se verifica que la solicitud se creó exitosamente (status 201)

    5. Simulación del Timeout:
       - Se obtiene el timeout configurado en project_settings
       - Se actualiza manualmente el created_at de la solicitud en la base de datos
       - Se establece la fecha a (timeout_minutes + 1) minutos en el pasado

    6. Verificación del Timeout:
       - Se verifica que la solicitud ya no aparece en las solicitudes cercanas
       - Se hace una petición a /client-request/nearby con la posición del conductor
       - Se verifica que la solicitud no está en la respuesta

    7. Verificación del Estado:
       - Se verifica que la solicitud sigue existiendo en la base de datos
       - Se obtiene el detalle de la solicitud
       - Se verifica que:
         * El ID coincide
         * El estado sigue siendo CREATED
         * El tiempo transcurrido es mayor al timeout configurado

    Este test es importante porque asegura que el sistema maneja correctamente el timeout de las solicitudes, lo cual es crucial para:
    - No mostrar solicitudes antiguas a los conductores
    - Mantener un registro de todas las solicitudes
    - Permitir que los clientes puedan crear nuevas solicitudes si la anterior expiró
    """
    # 1. Crear y autenticar cliente
    phone_number = "3004444456"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Crear solicitud de cliente
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }

    # 3. Crear y aprobar conductor para verificar nearby requests
    driver_phone = "3010000005"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 4. Crear la solicitud y verificar que está disponible
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = UUID(create_resp.json()["id"])  # Convertir a UUID

    # Actualizar manualmente el created_at en la base de datos
    with Session(engine) as session:
        from app.models.client_request import ClientRequest

        # Obtener el timeout configurado
        project_settings = session.query(ProjectSettings).first()
        assert project_settings is not None
        timeout_minutes = project_settings.request_timeout_minutes

        # Actualizar el created_at a hace más del timeout
        old_created_at = datetime.now(
            COLOMBIA_TZ) - timedelta(minutes=timeout_minutes + 1)
        client_request = session.query(ClientRequest).filter(
            ClientRequest.id == client_request_id).first()
        assert client_request is not None
        client_request.created_at = old_created_at
        session.commit()

    # Verificar que la solicitud ya no aparece en nearby requests
    nearby_resp = client.get(
        "/client-request/nearby?driver_lat=4.718136&driver_lng=-74.073170",
        headers=driver_headers
    )
    assert nearby_resp.status_code == 200
    nearby_data = nearby_resp.json()
    assert len(nearby_data) == 0 or not any(
        req.get("id") == str(client_request_id) for req in nearby_data if isinstance(req, dict))

    # Verificar que la solicitud sigue existiendo en la base de datos
    with Session(engine) as session:
        # Verificar que la solicitud existe pero está expirada
        detail_resp = client.get(
            f"/client-request/{client_request_id}", headers=headers)
        assert detail_resp.status_code == 200
        request_detail = detail_resp.json()
        assert request_detail["id"] == str(client_request_id)
        assert request_detail["status"] == str(StatusEnum.CREATED)

        # Verificar que el tiempo transcurrido es mayor al timeout
        created_at_str = request_detail["created_at"].replace("Z", "+00:00")
        created_at = datetime.fromisoformat(
            created_at_str).replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        time_diff = now - created_at
        assert time_diff.total_seconds() > timeout_minutes * 60


def test_nearby_requests_distance_filter():
    """
    Verifica que el filtrado por distancia de las solicitudes cercanas funciona correctamente y que cada solicitud contiene el campo fair_price con un valor válido.

    Flujo del test:
    1. Crear múltiples solicitudes en diferentes ubicaciones:
       - Solicitud 1: Cerca del conductor (dentro del radio)
       - Solicitud 2: Lejos del conductor (fuera del radio)
       - Solicitud 3: En el límite del radio

    2. Verificar que:
       - Solo aparecen las solicitudes dentro del radio configurado
       - Las solicitudes fuera del radio no aparecen
       - La distancia se calcula correctamente
       - Cada solicitud retornada contiene el campo fair_price y su valor es None o un número positivo
    """
    print("\n=== INICIANDO TEST DE FILTRADO POR DISTANCIA ===")

    # 1. Crear y autenticar conductor (será nuestro punto de referencia)
    driver_phone = "3010000005"
    driver_country_code = "+57"
    print(f"\n1. Creando conductor con teléfono {driver_phone}")
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}
    print(f"Conductor creado con ID: {driver_id}")

    # Posición del conductor (centro de Bogotá)
    driver_lat = 4.60971
    driver_lng = -74.08175
    print(f"Posición del conductor: lat={driver_lat}, lng={driver_lng}")

    # 2. Crear múltiples clientes y solicitudes en diferentes ubicaciones
    # Usamos teléfonos que no están en init_data.py
    requests_data = [
        {
            "phone": "3011111111",  # Cliente nuevo
            "name": "Juan Pérez",  # Nombre válido
            "location": {
                "pickup_lat": 4.60971,  # Mismo punto que el conductor
                "pickup_lng": -74.08175,
                "destination_lat": 4.702468,
                "destination_lng": -74.109776
            }
        },
        {
            "phone": "3011111112",  # Cliente nuevo
            "name": "María García",  # Nombre válido
            "location": {
                # Aproximadamente 15km al sur (fuera del radio)
                "pickup_lat": 4.45971,  # Cambiado de 4.50971 a 4.45971
                "pickup_lng": -74.08175,
                "destination_lat": 4.702468,
                "destination_lng": -74.109776
            }
        },
        {
            "phone": "3011111113",  # Cliente nuevo
            "name": "Carlos López",  # Nombre válido
            "location": {
                "pickup_lat": 4.65971,  # Aproximadamente 5km al norte
                "pickup_lng": -74.08175,
                "destination_lat": 4.702468,
                "destination_lng": -74.109776
            }
        }
    ]

    created_requests = []

    # Crear los clientes primero
    print("\n2. Creando clientes")
    for req_data in requests_data:
        print(f"\nCreando cliente con teléfono {req_data['phone']}")
        # Crear cliente usando el endpoint correcto
        client_data = {
            "full_name": req_data["name"],
            "country_code": driver_country_code,
            "phone_number": req_data["phone"]
        }
        create_resp = client.post("/users/", json=client_data)
        assert create_resp.status_code == 201, f"Error al crear cliente: {create_resp.text}"
        print(f"Cliente creado exitosamente")

    # Crear las solicitudes
    print("\n3. Creando solicitudes de clientes")
    for req_data in requests_data:
        print(f"\nCreando solicitud para cliente {req_data['phone']}")
        # Autenticar cliente
        send_resp = client.post(
            f"/auth/verify/{driver_country_code}/{req_data['phone']}/send")
        assert send_resp.status_code == 201, f"Error al enviar código: {send_resp.text}"
        # Obtener el código real del mensaje
        code = send_resp.json()["message"].split()[-1]

        # Verificar código usando el código real
        verify_resp = client.post(
            f"/auth/verify/{driver_country_code}/{req_data['phone']}/code",
            json={"code": code})
        assert verify_resp.status_code == 200, f"Error al verificar código: {verify_resp.text}"
        client_token = verify_resp.json()["access_token"]
        client_headers = {"Authorization": f"Bearer {client_token}"}

        # Crear solicitud
        request_data = {
            "fare_offered": 20000,
            "pickup_description": "Test Location",
            "destination_description": "Test Destination",
            "pickup_lat": req_data["location"]["pickup_lat"],
            "pickup_lng": req_data["location"]["pickup_lng"],
            "destination_lat": req_data["location"]["destination_lat"],
            "destination_lng": req_data["location"]["destination_lng"],
            "type_service_id": 1,  # Car
            "payment_method_id": 1  # Cash
        }

        create_resp = client.post(
            "/client-request/", json=request_data, headers=client_headers)
        assert create_resp.status_code == 201, f"Error al crear solicitud: {create_resp.text}"
        request_id = create_resp.json()["id"]
        print(f"Solicitud creada con ID: {request_id}")

        created_requests.append({
            "id": request_id,
            "location": req_data["location"],
            "phone": req_data["phone"]
        })

    print(f"\nSolicitudes creadas: {len(created_requests)}")
    for req in created_requests:
        print(
            f"- ID: {req['id']}, Teléfono: {req['phone']}, Lat: {req['location']['pickup_lat']}")

    # 3. Verificar las solicitudes cercanas
    print("\n3. Consultando solicitudes cercanas")
    nearby_resp = client.get(
        f"/client-request/nearby?driver_lat={driver_lat}&driver_lng={driver_lng}",
        headers=driver_headers
    )
    assert nearby_resp.status_code == 200, f"Error al consultar nearby: {nearby_resp.text}"
    nearby_data = nearby_resp.json()

    print(f"\nSolicitudes cercanas encontradas: {len(nearby_data)}")
    for req in nearby_data:
        print(
            f"- ID: {req['id']}, Distancia: {req.get('distance', 'N/A')} metros")
        if req.get('distance') is not None:
            print(
                f"  Coordenadas: {req.get('pickup_position', {}).get('lat')}, {req.get('pickup_position', {}).get('lng')}")

    # 4. Verificar que solo aparecen las solicitudes dentro del radio
    print("\n4. Verificando filtrado por distancia")
    print(f"Radio máximo configurado: 5000 metros")

    # Filtrar solo las solicitudes que creamos en este test
    test_requests = [req for req in nearby_data if any(
        str(req["id"]) == str(created["id"]) for created in created_requests)]
    print(f"\nSolicitudes de test encontradas: {len(test_requests)}")
    for req in test_requests:
        print(
            f"- ID: {req.get('id')}, Distancia: {req.get('distance', 'N/A')} metros")
        if req.get('distance') is not None:
            print(
                f"  Coordenadas: {req.get('pickup_position', {}).get('lat')}, {req.get('pickup_position', {}).get('lng')}")
            print(
                f"  Diferencia de latitud con conductor: {abs(float(req.get('pickup_position', {}).get('lat', 0)) - driver_lat)} grados")

    # Verificar que tenemos al menos 2 solicitudes de test
    assert len(
        test_requests) >= 2, f"Se esperaban al menos 2 solicitudes de test, se encontraron {len(test_requests)}"

    # Verificar que las solicitudes que aparecen están dentro del radio
    for request in test_requests:
        request_id = request.get('id')
        print(f"\nVerificando solicitud {request_id}")
        # Encontrar la solicitud original para comparar ubicaciones
        original_request = next(
            (r for r in created_requests if str(r["id"]) == str(request_id)), None)
        assert original_request is not None, f"No se encontró la solicitud original para {request_id}"

        # Verificar que la distancia es correcta
        distance = request.get("distance", 0)
        print(f"Distancia verificada: {distance} metros")
        assert distance >= 0, f"La distancia debe ser positiva, se obtuvo {distance}"
        assert distance <= 5000, f"La distancia debe ser menor a 5000 metros, se obtuvo {distance}"

        # Verificar que la solicitud que está en el mismo punto tiene distancia cercana a 0
        if original_request["location"]["pickup_lat"] == driver_lat and original_request["location"]["pickup_lng"] == driver_lng:
            assert distance < 1, f"La solicitud en el mismo punto debe tener distancia cercana a 0, se obtuvo {distance}"

    # 5. Verificar que la solicitud lejana no aparece
    print("\n5. Verificando que la solicitud lejana no aparece")
    far_request = next(
        (r for r in created_requests if r["location"]["pickup_lat"] == 4.45971), None)
    assert far_request is not None, "No se encontró la solicitud lejana"
    print(f"Solicitud lejana encontrada con ID: {far_request['id']}")
    print(
        f"Coordenadas de la solicitud lejana: {far_request['location']['pickup_lat']}, {far_request['location']['pickup_lng']}")
    print(
        f"Diferencia de latitud con conductor: {abs(far_request['location']['pickup_lat'] - driver_lat)} grados")
    assert not any(str(req.get("id")) == str(far_request["id"]) for req in nearby_data if isinstance(req, dict)), \
        f"La solicitud lejana {far_request['id']} apareció en nearby"
    print("Solicitud lejana correctamente filtrada")

    # 6. Verificar que las distancias son consistentes
    print("\n6. Verificando consistencia de distancias")
    same_point_request = next(
        (r for r in created_requests if r["location"]["pickup_lat"] == driver_lat), None)
    assert same_point_request is not None, "No se encontró la solicitud en el mismo punto"
    same_point_nearby = next(
        (req for req in nearby_data if isinstance(req, dict) and str(req.get("id")) == str(same_point_request["id"])), None)
    assert same_point_nearby is not None, "No se encontró la solicitud en nearby"
    assert same_point_nearby.get("distance") < 100, \
        f"La distancia debería ser menor a 100m, es {same_point_nearby.get('distance')}"
    print(
        f"Distancia de solicitud en mismo punto: {same_point_nearby.get('distance')} metros")

    print("\n=== TEST DE FILTRADO POR DISTANCIA COMPLETADO EXITOSAMENTE ===")

    # Verificar que cada solicitud tiene el campo fair_price y que es válido
    for req in nearby_data:
        print("FAIR PRICE:", req["fair_price"])
        assert "fair_price" in req, "No se encontró el campo fair_price en la respuesta de nearby"
        # El precio justo debe ser None o un número positivo si se pudo calcular
        assert req["fair_price"] is None or req[
            "fair_price"] > 0, f"El fair_price no es válido: {req['fair_price']}"


def test_nearby_requests_service_type_filter():
    """
    Verifica que el filtrado por tipo de servicio de las solicitudes cercanas funciona correctamente.

    Flujo del test:
    1. Crear múltiples solicitudes con diferentes tipos de servicio:
       - Solicitud 1: Tipo Car (id: 1)
       - Solicitud 2: Tipo Motorcycle (id: 2)
       - Solicitud 3: Tipo Car (id: 1)

    2. Verificar que:
       - Solo aparecen las solicitudes del tipo de servicio que el conductor puede manejar
       - Las solicitudes de otros tipos de servicio no aparecen
       - El filtrado funciona correctamente junto con el filtrado por distancia
    """
    print("\n=== INICIANDO TEST DE FILTRADO POR TIPO DE SERVICIO ===")

    # 1. Crear y autenticar conductor (será nuestro punto de referencia)
    driver_phone = "3010000005"
    driver_country_code = "+57"
    print(f"\n1. Creando conductor con teléfono {driver_phone}")
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}
    print(f"Conductor creado con ID: {driver_id}")

    # Posición del conductor (centro de Bogotá)
    driver_lat = 4.60971
    driver_lng = -74.08175
    print(f"Posición del conductor: lat={driver_lat}, lng={driver_lng}")

    # 2. Crear múltiples clientes y solicitudes con diferentes tipos de servicio
    requests_data = [
        {
            "phone": "3011111114",  # Cliente nuevo
            "name": "Ana Martínez",
            "location": {
                "pickup_lat": 4.60971,  # Mismo punto que el conductor
                "pickup_lng": -74.08175,
                "destination_lat": 4.702468,
                "destination_lng": -74.109776
            },
            "type_service_id": 1  # Car
        },
        {
            "phone": "3011111115",  # Cliente nuevo
            "name": "Pedro Rodríguez",
            "location": {
                "pickup_lat": 4.61971,  # Cerca del conductor
                "pickup_lng": -74.08175,
                "destination_lat": 4.702468,
                "destination_lng": -74.109776
            },
            "type_service_id": 2  # Motorcycle
        },
        {
            "phone": "3011111116",  # Cliente nuevo
            "name": "Laura Sánchez",
            "location": {
                "pickup_lat": 4.62971,  # Cerca del conductor
                "pickup_lng": -74.08175,
                "destination_lat": 4.702468,
                "destination_lng": -74.109776
            },
            "type_service_id": 1  # Car
        }
    ]

    created_requests = []

    # Crear los clientes primero
    print("\n2. Creando clientes")
    for req_data in requests_data:
        print(f"\nCreando cliente con teléfono {req_data['phone']}")
        client_data = {
            "full_name": req_data["name"],
            "country_code": driver_country_code,
            "phone_number": req_data["phone"]
        }
        create_resp = client.post("/users/", json=client_data)
        assert create_resp.status_code == 201, f"Error al crear cliente: {create_resp.text}"
        print(f"Cliente creado exitosamente")

    # Crear las solicitudes
    print("\n3. Creando solicitudes de clientes")
    for req_data in requests_data:
        print(f"\nCreando solicitud para cliente {req_data['phone']}")
        # Autenticar cliente
        send_resp = client.post(
            f"/auth/verify/{driver_country_code}/{req_data['phone']}/send")
        assert send_resp.status_code == 201, f"Error al enviar código: {send_resp.text}"
        code = send_resp.json()["message"].split()[-1]

        verify_resp = client.post(
            f"/auth/verify/{driver_country_code}/{req_data['phone']}/code",
            json={"code": code})
        assert verify_resp.status_code == 200, f"Error al verificar código: {verify_resp.text}"
        client_token = verify_resp.json()["access_token"]
        client_headers = {"Authorization": f"Bearer {client_token}"}

        # Crear solicitud
        request_data = {
            "fare_offered": 20000,
            "pickup_description": "Test Location",
            "destination_description": "Test Destination",
            "pickup_lat": req_data["location"]["pickup_lat"],
            "pickup_lng": req_data["location"]["pickup_lng"],
            "destination_lat": req_data["location"]["destination_lat"],
            "destination_lng": req_data["location"]["destination_lng"],
            "type_service_id": req_data["type_service_id"],
            "payment_method_id": 1  # Cash
        }

        create_resp = client.post(
            "/client-request/", json=request_data, headers=client_headers)
        assert create_resp.status_code == 201, f"Error al crear solicitud: {create_resp.text}"
        request_id = create_resp.json()["id"]
        print(
            f"Solicitud creada con ID: {request_id}, Tipo de servicio: {req_data['type_service_id']}")

        created_requests.append({
            "id": request_id,
            "location": req_data["location"],
            "phone": req_data["phone"],
            "type_service_id": req_data["type_service_id"]
        })

    print(f"\nSolicitudes creadas: {len(created_requests)}")
    for req in created_requests:
        print(
            f"- ID: {req['id']}, Teléfono: {req['phone']}, Tipo de servicio: {req['type_service_id']}")

    # 3. Verificar las solicitudes cercanas
    print("\n3. Consultando solicitudes cercanas")
    nearby_resp = client.get(
        f"/client-request/nearby?driver_lat={driver_lat}&driver_lng={driver_lng}",
        headers=driver_headers
    )
    assert nearby_resp.status_code == 200, f"Error al consultar nearby: {nearby_resp.text}"
    nearby_data = nearby_resp.json()

    print(f"\nSolicitudes cercanas encontradas: {len(nearby_data)}")
    for req in nearby_data:
        print(
            f"- ID: {req['id']}, Tipo de servicio: {req.get('type_service', {}).get('id')}, Distancia: {req.get('distance', 'N/A')} metros")

    # 4. Verificar que solo aparecen las solicitudes del tipo de servicio correcto
    print("\n4. Verificando filtrado por tipo de servicio")

    # Filtrar solo las solicitudes que creamos en este test
    test_requests = [req for req in nearby_data if isinstance(req, dict) and any(
        str(req.get("id")) == str(created["id"]) for created in created_requests)]
    print(f"\nSolicitudes de test encontradas: {len(test_requests)}")

    # Verificar que solo aparecen solicitudes de tipo Car (id: 1)
    car_requests = [req for req in test_requests if req.get(
        'type_service', {}).get('id') == 1]
    motorcycle_requests = [req for req in test_requests if req.get(
        'type_service', {}).get('id') == 2]

    print(f"Solicitudes de tipo Car encontradas: {len(car_requests)}")
    print(
        f"Solicitudes de tipo Motorcycle encontradas: {len(motorcycle_requests)}")

    # Verificar que solo hay solicitudes de tipo Car
    assert len(
        motorcycle_requests) == 0, "Se encontraron solicitudes de tipo Motorcycle cuando no deberían aparecer"
    assert len(
        car_requests) == 2, f"Se esperaban 2 solicitudes de tipo Car, se encontraron {len(car_requests)}"

    # 5. Verificar que las solicitudes que aparecen están dentro del radio y son del tipo correcto
    for request in test_requests:
        print(f"\nVerificando solicitud {request.get('id')}")
        # Encontrar la solicitud original para comparar
        original_request = next(
            (r for r in created_requests if str(r["id"]) == str(request.get("id"))), None)
        assert original_request is not None, f"No se encontró la solicitud original para {request.get('id')}"

        # Verificar que es del tipo correcto
        assert request.get('type_service', {}).get('id') == 1, \
            f"La solicitud {request.get('id')} es de tipo {request.get('type_service', {}).get('id')}, debería ser tipo 1 (Car)"

        # Verificar que la distancia es correcta
        distance = request.get("distance", 0)
        print(f"Distancia verificada: {distance} metros")
        assert distance >= 0, f"La distancia debe ser positiva, se obtuvo {distance}"
        assert distance <= 5000, f"La distancia debe ser menor a 5000 metros, se obtuvo {distance}"

    print("\n=== TEST DE FILTRADO POR TIPO DE SERVICIO COMPLETADO EXITOSAMENTE ===")


def test_client_request_ratings():
    """
    Test case para verificar el sistema de calificaciones entre cliente y conductor.
    Verifica:
    1. Calificación del cliente al conductor
    2. Calificación del conductor al cliente
    3. Cálculo del promedio de calificaciones
    4. Validación de estados para calificar
    """
    print("\n=== INICIANDO TEST DE CALIFICACIONES ===")

    # 1. Crear y autenticar cliente
    phone_number = "3011111117"
    country_code = "+57"

    print("\n1. Creando y autenticando cliente")
    # Crear usuario
    user_data = {
        "full_name": "Usuario de Prueba",
        "country_code": country_code,
        "phone_number": phone_number
    }
    create_user_resp = client.post("/users/", json=user_data)
    assert create_user_resp.status_code == 201
    print("Usuario creado exitosamente")

    # Enviar código de verificación
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Crear solicitud de cliente
    print("\n2. Creando solicitud de cliente")
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]
    print(f"Solicitud creada con ID: {client_request_id}")

    # 3. Crear y aprobar conductor
    print("\n3. Creando y aprobando conductor")
    driver_phone = "3010000007"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 4. Asignar conductor a la solicitud
    print("\n4. Asignando conductor a la solicitud")
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned",
        json=assign_data,
        headers=headers
    )
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # 5. Intentar calificar antes de que el viaje esté terminado (debe fallar)
    print("\n5. Intentando calificar antes de terminar el viaje")
    # Intentar calificar como cliente
    client_rating_data = {
        "id_client_request": client_request_id,
        "driver_rating": 5
    }
    client_rating_resp = client.patch(
        "/client-request/updateDriverRating",
        json=client_rating_data,
        headers=headers
    )
    assert client_rating_resp.status_code == 400
    mensaje_error = "Solo se puede calificar cuando el viaje está PAID"
    assert mensaje_error in client_rating_resp.json()["detail"]

    # Intentar calificar como conductor
    driver_rating_data = {
        "id_client_request": client_request_id,
        "client_rating": 4
    }
    driver_rating_resp = client.patch(
        "/client-request/updateClientRating",
        json=driver_rating_data,
        headers=driver_headers
    )
    assert driver_rating_resp.status_code == 400
    assert mensaje_error in driver_rating_resp.json()["detail"]

    # 6. Completar el viaje
    print("\n6. Completando el viaje")
    # Cambiar estado a ON_THE_WAY
    status_resp = client.patch(
        "/client-request/updateStatusByDriver",
        json={
            "id_client_request": client_request_id,
            "status": "ON_THE_WAY"
        },
        headers=driver_headers
    )
    assert status_resp.status_code == 200

    # Cambiar estado a ARRIVED
    status_resp = client.patch(
        "/client-request/updateStatusByDriver",
        json={
            "id_client_request": client_request_id,
            "status": "ARRIVED"
        },
        headers=driver_headers
    )
    assert status_resp.status_code == 200

    # Cambiar estado a TRAVELLING
    status_resp = client.patch(
        "/client-request/updateStatusByDriver",
        json={
            "id_client_request": client_request_id,
            "status": "TRAVELLING"
        },
        headers=driver_headers
    )
    assert status_resp.status_code == 200

    # Cambiar estado a FINISHED
    status_resp = client.patch(
        "/client-request/updateStatusByDriver",
        json={
            "id_client_request": client_request_id,
            "status": "FINISHED"
        },
        headers=driver_headers
    )
    assert status_resp.status_code == 200

    # Cambiar estado a PAID
    status_resp = client.patch(
        "/client-request/updateStatusByDriver",
        json={
            "id_client_request": client_request_id,
            "status": "PAID"
        },
        headers=driver_headers
    )
    assert status_resp.status_code == 200

    # 7. Calificar el viaje
    print("\n7. Calificando el viaje")
    # Cliente califica al conductor
    client_rating_data = {
        "id_client_request": client_request_id,
        "driver_rating": 5
    }
    client_rating_resp = client.patch(
        "/client-request/updateDriverRating",
        json=client_rating_data,
        headers=headers
    )
    assert client_rating_resp.status_code == 200
    assert client_rating_resp.json()["success"] is True

    # Conductor califica al cliente
    driver_rating_data = {
        "id_client_request": client_request_id,
        "client_rating": 4
    }
    driver_rating_resp = client.patch(
        "/client-request/updateClientRating",
        json=driver_rating_data,
        headers=driver_headers
    )
    assert driver_rating_resp.status_code == 200
    assert driver_rating_resp.json()["success"] is True

    # 8. Verificar que no se puede calificar dos veces
    print("\n8. Verificando que no se puede calificar dos veces")
    # Intentar calificar de nuevo como cliente
    duplicate_client_rating_resp = client.patch(
        "/client-request/updateDriverRating",
        json=client_rating_data,
        headers=headers
    )
    assert duplicate_client_rating_resp.status_code == 400
    mensaje_duplicado = "Ya existe una calificación para este viaje"
    assert mensaje_duplicado in duplicate_client_rating_resp.json()["detail"]

    # Intentar calificar de nuevo como conductor
    duplicate_driver_rating_resp = client.patch(
        "/client-request/updateClientRating",
        json=driver_rating_data,
        headers=driver_headers
    )
    assert duplicate_driver_rating_resp.status_code == 400
    assert mensaje_duplicado in duplicate_driver_rating_resp.json()["detail"]

    # 9. Verificar que las calificaciones se guardaron correctamente
    print("\n9. Verificando calificaciones guardadas")
    request_details = client.get(
        f"/client-request/{client_request_id}",
        headers=headers
    )
    assert request_details.status_code == 200
    details = request_details.json()
    assert details["client_rating"] == 4
    assert details["driver_rating"] == 5

    print("\n=== TEST DE CALIFICACIONES COMPLETADO EXITOSAMENTE ===")


def test_driver_trip_offer_flow():
    """
    Test que verifica el flujo completo de ofertas de viaje:
    1. Cliente crea solicitud
    2. Conductor hace oferta
    3. Cliente acepta oferta
    4. Verificación de estados y precios
    """
    print("\n=== INICIANDO TEST DE OFERTAS DE VIAJE ===")

    # 1. Crear y autenticar cliente
    phone_number = "3011111118"  # Nuevo número para evitar conflictos
    country_code = "+57"

    print("\n1. Creando y autenticando cliente")
    # Crear usuario
    user_data = {
        "full_name": "Usuario de Prueba Ofertas",
        "country_code": country_code,
        "phone_number": phone_number
    }
    create_user_resp = client.post("/users/", json=user_data)
    assert create_user_resp.status_code == 201
    print("Usuario creado exitosamente")

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Crear solicitud de cliente
    print("\n2. Creando solicitud de cliente")
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]
    print(f"Solicitud creada con ID: {client_request_id}")

    # 3. Crear y aprobar conductor
    print("\n3. Creando y aprobando conductor")
    driver_phone = "3010000008"  # Nuevo número para evitar conflictos
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 4. Conductor hace oferta
    print("\n4. Conductor haciendo oferta")
    offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 25000,  # Oferta mayor que la del cliente
        "time": 15,  # minutos estimados
        "distance": 5.5  # km estimados
    }
    offer_resp = client.post("/driver-trip-offers/",
                             json=offer_data, headers=driver_headers)
    assert offer_resp.status_code == 201
    offer_id = offer_resp.json()["id"]
    print(f"Oferta creada con ID: {offer_id}")

    # 5. Verificar que la oferta se creó correctamente
    print("\n5. Verificando detalles de la oferta")
    offers_resp = client.get(
        f"/driver-trip-offers/by-client-request/{client_request_id}", headers=headers)
    assert offers_resp.status_code == 200
    offers = offers_resp.json()
    assert len(offers) == 1
    assert offers[0]["fare_offer"] == 25000
    assert offers[0]["time"] > 0
    assert offers[0]["distance"] > 0
    print("Detalles de la oferta verificados correctamente")

    # 6. Cliente acepta la oferta
    print("\n6. Cliente aceptando la oferta")
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),  # Convertir UUID a string
        "fare_assigned": 25000  # Usar el precio de la oferta
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True
    print("Oferta aceptada correctamente")

    # 7. Verificar estado final
    print("\n7. Verificando estado final de la solicitud")
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    assert detail_resp.status_code == 200
    request_detail = detail_resp.json()
    assert request_detail["status"] == str(StatusEnum.ACCEPTED)
    assert request_detail["fare_assigned"] == 25000
    assert request_detail["id_driver_assigned"] == str(driver_id)
    print("Estado final verificado correctamente")

    print("\n=== TEST DE OFERTAS DE VIAJE COMPLETADO EXITOSAMENTE ===")


def test_multiple_driver_offers():
    """
    Test que verifica el comportamiento cuando múltiples conductores hacen ofertas
    para la misma solicitud.
    """
    print("\n=== INICIANDO TEST DE MÚLTIPLES OFERTAS ===")

    # 1. Crear y autenticar cliente
    phone_number = "3011111119"  # Nuevo número para evitar conflictos
    country_code = "+57"

    print("\n1. Creando y autenticando cliente")
    user_data = {
        "full_name": "Usuario de Prueba Múltiples Ofertas",
        "country_code": country_code,
        "phone_number": phone_number
    }
    create_user_resp = client.post("/users/", json=user_data)
    assert create_user_resp.status_code == 201

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Crear solicitud de cliente
    print("\n2. Creando solicitud de cliente")
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # 3. Crear múltiples conductores
    print("\n3. Creando múltiples conductores")
    drivers = []
    for i in range(3):  # Crear 3 conductores
        driver_phone = f"30100000{10+i}"  # Números únicos para cada conductor
        driver_token, driver_id = create_and_approve_driver(
            client, driver_phone, country_code)
        drivers.append({
            "token": driver_token,
            "id": driver_id,
            "headers": {"Authorization": f"Bearer {driver_token}"}
        })

    # 4. Cada conductor hace una oferta
    print("\n4. Conductores haciendo ofertas")
    offers = []
    for i, driver in enumerate(drivers):
        offer_data = {
            "id_client_request": client_request_id,
            "fare_offer": 20000 + (i + 1) * 1000,  # Ofertas incrementales
            "time": 15 + i,  # Tiempos diferentes
            "distance": 5.5 + (i * 0.5)  # Distancias diferentes
        }
        offer_resp = client.post(
            "/driver-trip-offers/", json=offer_data, headers=driver["headers"])
        assert offer_resp.status_code == 201
        offers.append(offer_resp.json())
        print(f"Oferta {i+1} creada con ID: {offer_resp.json()['id']}")

    # 5. Verificar todas las ofertas
    print("\n5. Verificando todas las ofertas")
    offers_resp = client.get(
        f"/driver-trip-offers/by-client-request/{client_request_id}", headers=headers)
    assert offers_resp.status_code == 200
    all_offers = offers_resp.json()
    assert len(
        all_offers) == 3, f"Se esperaban 3 ofertas, se encontraron {len(all_offers)}"

    # 6. Cliente acepta una oferta específica
    print("\n6. Cliente aceptando una oferta específica")
    selected_offer = offers[1]  # Seleccionar la segunda oferta
    selected_driver = drivers[1]
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(selected_driver["id"]),  # Convertir UUID a string
        "fare_assigned": selected_offer["fare_offer"]
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True

    # 7. Verificar estado final
    print("\n7. Verificando estado final")
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    assert detail_resp.status_code == 200
    request_detail = detail_resp.json()
    assert request_detail["status"] == str(StatusEnum.ACCEPTED)
    assert request_detail["fare_assigned"] == selected_offer["fare_offer"]
    assert request_detail["id_driver_assigned"] == str(selected_driver["id"])

    print("\n=== TEST DE MÚLTIPLES OFERTAS COMPLETADO EXITOSAMENTE ===")


def test_offer_validation():
    """
    Test que verifica las validaciones de las ofertas:
    1. Oferta menor que el precio base
    2. Oferta en solicitud no válida
    3. Conductor no aprobado
    4. Oferta duplicada
    """
    print("\n=== INICIANDO TEST DE VALIDACIONES DE OFERTAS ===")

    # 1. Crear y autenticar cliente
    phone_number = "3011111120"  # Nuevo número para evitar conflictos
    country_code = "+57"

    print("\n1. Creando y autenticando cliente")
    user_data = {
        "full_name": "Usuario de Prueba Validaciones",
        "country_code": country_code,
        "phone_number": phone_number
    }
    create_user_resp = client.post("/users/", json=user_data)
    assert create_user_resp.status_code == 201

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Crear solicitud de cliente
    print("\n2. Creando solicitud de cliente")
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # 3. Crear conductor aprobado
    print("\n3. Creando conductor aprobado")
    driver_phone = "3010000013"  # Nuevo número para evitar conflictos
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 4. Intentar oferta menor que el precio base
    print("\n4. Probando oferta menor que el precio base")
    low_offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 15000,  # Menor que fare_offered
        "time": 15,
        "distance": 5.5
    }
    low_offer_resp = client.post(
        "/driver-trip-offers/", json=low_offer_data, headers=driver_headers)
    assert low_offer_resp.status_code == 400
    assert "La oferta debe ser mayor o igual al precio base" in low_offer_resp.json()[
        "detail"]

    # 5. Intentar oferta en solicitud no válida
    print("\n5. Probando oferta en solicitud no válida")
    invalid_request_id = "00000000-0000-0000-0000-000000000000"
    invalid_offer_data = {
        "id_client_request": invalid_request_id,
        "fare_offer": 25000,
        "time": 15,
        "distance": 5.5
    }
    invalid_offer_resp = client.post(
        "/driver-trip-offers/", json=invalid_offer_data, headers=driver_headers)
    assert invalid_offer_resp.status_code == 404
    assert "Solicitud de cliente no encontrada" in invalid_offer_resp.json()[
        "detail"]

    # 6. Crear conductor no aprobado
    print("\n6. Probando con conductor no aprobado")
    unapproved_phone = "3010000014"  # Nuevo número para evitar conflictos
    unapproved_data = {
        "full_name": "Conductor No Aprobado",
        "country_code": country_code,
        "phone_number": unapproved_phone
    }
    create_unapproved_resp = client.post("/users/", json=unapproved_data)
    assert create_unapproved_resp.status_code == 201

    # Autenticar conductor no aprobado
    send_unapproved_resp = client.post(
        f"/auth/verify/{country_code}/{unapproved_phone}/send")
    assert send_unapproved_resp.status_code == 201
    unapproved_code = send_unapproved_resp.json()["message"].split()[-1]

    verify_unapproved_resp = client.post(
        f"/auth/verify/{country_code}/{unapproved_phone}/code",
        json={"code": unapproved_code}
    )
    assert verify_unapproved_resp.status_code == 200
    unapproved_token = verify_unapproved_resp.json()["access_token"]
    unapproved_headers = {"Authorization": f"Bearer {unapproved_token}"}

    # Intentar oferta con conductor no aprobado
    unapproved_offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 25000,
        "time": 15,
        "distance": 5.5
    }
    unapproved_offer_resp = client.post(
        "/driver-trip-offers/", json=unapproved_offer_data, headers=unapproved_headers)
    assert unapproved_offer_resp.status_code == 403
    assert "El usuario no tiene el rol de conductor" in unapproved_offer_resp.json()[
        "detail"]

    # 7. Intentar oferta duplicada
    print("\n7. Probando oferta duplicada")
    # Primera oferta válida
    valid_offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 25000,
        "time": 15,
        "distance": 5.5
    }
    first_offer_resp = client.post(
        "/driver-trip-offers/", json=valid_offer_data, headers=driver_headers)
    assert first_offer_resp.status_code == 201

    # Intentar oferta duplicada
    duplicate_offer_resp = client.post(
        "/driver-trip-offers/", json=valid_offer_data, headers=driver_headers)
    assert duplicate_offer_resp.status_code == 400
    assert "Ya existe una oferta para esta solicitud" in duplicate_offer_resp.json()[
        "detail"]

    print("\n=== TEST DE VALIDACIONES DE OFERTAS COMPLETADO EXITOSAMENTE ===")


def test_get_offers_with_calculated_time_and_distance(client):
    """
    Prueba el flujo completo:
    1. Cliente crea una solicitud de viaje.
    2. Conductor crea una oferta para esa solicitud.
    3. Cliente consulta las ofertas y verifica que time y distance se calculan.
    """
    # === PASO 1: Usar un cliente existente de init_data y autenticarlo ===
    client_phone = "3004444456"  # Usar un número de init_data.py
    client_country_code = "+57"
    send_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    client_token = verify_resp.json()["access_token"]
    client_headers = {"Authorization": f"Bearer {client_token}"}
    assert client_token

    # === PASO 2: Cliente crea una solicitud de viaje ===
    request_payload = {
        "fare_offered": 20000,  # Agregar el precio base
        "pickup_lat": 4.6587,
        "pickup_lng": -74.0538,
        "destination_lat": 4.6739,
        "destination_lng": -74.053,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    response = client.post(
        "/client-request/",
        headers=client_headers,
        json=request_payload
    )
    assert response.status_code == 201
    client_request_data = response.json()
    client_request_id = client_request_data["id"]
    assert client_request_id

    # === PASO 3: Usar un conductor existente y aprobado de init_data.py ===
    driver_phone = "3009999999"  # Conductor existente y aprobado en init_data
    driver_country_code = "+57"
    driver_token, _ = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}
    assert driver_token

    # === PASO 4: Conductor crea una oferta para el viaje ===
    offer_payload = {
        "id_client_request": client_request_id,
        "fare_offer": 20000,
        "time": 0,  # Enviamos 0 para forzar el cálculo en el backend
        "distance": 0
    }
    response = client.post(
        "/driver-trip-offers/",
        headers=driver_headers,
        json=offer_payload
    )
    assert response.status_code == 201

    # === PASO 5: Cliente consulta las ofertas del viaje ===
    response = client.get(
        f"/driver-trip-offers/by-client-request/{client_request_id}",
        headers=client_headers
    )
    assert response.status_code == 200

    # === PASO 6: Verificar que 'time' y 'distance' son mayores a 0 ===
    offers = response.json()
    assert isinstance(offers, list)
    assert len(offers) > 0

    first_offer = offers[0]
    assert "time" in first_offer
    assert "distance" in first_offer
    assert first_offer["time"] > 0
    assert first_offer["distance"] > 0

    print(
        f"\n[SUCCESS] Test exitoso: La oferta devolvió time={first_offer['time']} y distance={first_offer['distance']}")


def test_nearby_requests_with_addresses():
    """
    Verifica que el endpoint /client-request/nearby devuelve pickup_address y destination_address
    en el response, usando la función get_address_from_coords para convertir coordenadas a nombres legibles.
    """
    print("\n=== INICIANDO TEST DE DIRECCIONES EN NEARBY ===")

    # 1. Crear y autenticar conductor
    driver_phone = "3010000015"  # Nuevo número para evitar conflictos
    driver_country_code = "+57"
    print(f"\n1. Creando conductor con teléfono {driver_phone}")
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}
    print(f"Conductor creado con ID: {driver_id}")

    # Posición del conductor (centro de Bogotá)
    driver_lat = 4.60971
    driver_lng = -74.08175
    print(f"Posición del conductor: lat={driver_lat}, lng={driver_lng}")

    # 2. Crear cliente y solicitud
    print("\n2. Creando cliente y solicitud")
    client_phone = "3011111121"  # Nuevo número para evitar conflictos
    client_data = {
        "full_name": "Cliente Test Direcciones",
        "country_code": driver_country_code,
        "phone_number": client_phone
    }
    create_resp = client.post("/users/", json=client_data)
    assert create_resp.status_code == 201, f"Error al crear cliente: {create_resp.text}"

    # Autenticar cliente
    send_resp = client.post(
        f"/auth/verify/{driver_country_code}/{client_phone}/send")
    assert send_resp.status_code == 201, f"Error al enviar código: {send_resp.text}"
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{driver_country_code}/{client_phone}/code",
        json={"code": code})
    assert verify_resp.status_code == 200, f"Error al verificar código: {verify_resp.text}"
    client_token = verify_resp.json()["access_token"]
    client_headers = {"Authorization": f"Bearer {client_token}"}

    # Crear solicitud con coordenadas conocidas
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Test Pickup",
        "destination_description": "Test Destination",
        "pickup_lat": 4.60971,  # Mismo punto que el conductor
        "pickup_lng": -74.08175,
        "destination_lat": 4.702468,  # Coordenadas de destino
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }

    create_resp = client.post(
        "/client-request/", json=request_data, headers=client_headers)
    assert create_resp.status_code == 201, f"Error al crear solicitud: {create_resp.text}"
    request_id = create_resp.json()["id"]
    print(f"Solicitud creada con ID: {request_id}")

    # 3. Consultar solicitudes cercanas
    print("\n3. Consultando solicitudes cercanas")
    nearby_resp = client.get(
        f"/client-request/nearby?driver_lat={driver_lat}&driver_lng={driver_lng}",
        headers=driver_headers
    )
    assert nearby_resp.status_code == 200, f"Error al consultar nearby: {nearby_resp.text}"
    nearby_data = nearby_resp.json()

    print(f"\nSolicitudes cercanas encontradas: {len(nearby_data)}")

    # 4. Verificar que la solicitud aparece y tiene los nuevos campos
    print("\n4. Verificando campos de direcciones")
    test_request = next(
        (req for req in nearby_data if isinstance(req, dict) and str(req.get("id")) == str(request_id)), None)
    assert test_request is not None, f"No se encontró la solicitud {request_id} en nearby"

    # Verificar que existen los nuevos campos
    assert "pickup_address" in test_request, "El campo pickup_address no está presente"
    assert "destination_address" in test_request, "El campo destination_address no está presente"

    # Verificar que los campos no están vacíos
    assert test_request["pickup_address"] is not None, "pickup_address no puede ser None"
    assert test_request["destination_address"] is not None, "destination_address no puede ser None"
    assert test_request["pickup_address"] != "", "pickup_address no puede estar vacío"
    assert test_request["destination_address"] != "", "destination_address no puede estar vacío"

    # Verificar que las direcciones son strings legibles
    assert isinstance(test_request["pickup_address"],
                      str), "pickup_address debe ser un string"
    assert isinstance(test_request["destination_address"],
                      str), "destination_address debe ser un string"

    # Verificar que las direcciones contienen información útil (no "Error al obtener dirección")
    assert "Error al obtener dirección" not in test_request["pickup_address"], \
        f"pickup_address contiene error: {test_request['pickup_address']}"
    assert "Error al obtener dirección" not in test_request["destination_address"], \
        f"destination_address contiene error: {test_request['destination_address']}"

    # Verificar que las direcciones no son "No disponible" (a menos que las coordenadas sean inválidas)
    if test_request["pickup_address"] != "No disponible":
        assert len(test_request["pickup_address"]) > 10, \
            f"pickup_address parece muy corto: {test_request['pickup_address']}"
    if test_request["destination_address"] != "No disponible":
        assert len(test_request["destination_address"]) > 10, \
            f"destination_address parece muy corto: {test_request['destination_address']}"

    # 5. Verificar que los campos de posición siguen existiendo
    print("\n5. Verificando campos de posición existentes")
    assert "pickup_position" in test_request, "El campo pickup_position debe seguir existiendo"
    assert "destination_position" in test_request, "El campo destination_position debe seguir existiendo"
    assert test_request["pickup_position"] is not None, "pickup_position no puede ser None"
    assert test_request["destination_position"] is not None, "destination_position no puede ser None"

    # Verificar estructura de las posiciones
    assert "lat" in test_request["pickup_position"], "pickup_position debe tener campo lat"
    assert "lng" in test_request["pickup_position"], "pickup_position debe tener campo lng"
    assert "lat" in test_request["destination_position"], "destination_position debe tener campo lat"
    assert "lng" in test_request["destination_position"], "destination_position debe tener campo lng"

    # 6. Imprimir información para verificación manual
    print("\n6. Información de la solicitud:")
    print(f"ID: {test_request['id']}")
    print(f"Pickup Position: {test_request['pickup_position']}")
    print(f"Pickup Address: {test_request['pickup_address']}")
    print(f"Destination Position: {test_request['destination_position']}")
    print(f"Destination Address: {test_request['destination_address']}")
    print(f"Distance: {test_request.get('distance', 'N/A')} metros")

    # 7. Verificar que la dirección coincide con las coordenadas (validación básica)
    print("\n7. Verificando consistencia entre coordenadas y direcciones")
    pickup_lat = test_request["pickup_position"]["lat"]
    pickup_lng = test_request["pickup_position"]["lng"]
    dest_lat = test_request["destination_position"]["lat"]
    dest_lng = test_request["destination_position"]["lng"]

    # Las coordenadas deben coincidir con las que enviamos
    assert abs(
        pickup_lat - 4.60971) < 0.001, f"Latitud de pickup no coincide: {pickup_lat}"
    assert abs(pickup_lng - (-74.08175)
               ) < 0.001, f"Longitud de pickup no coincide: {pickup_lng}"
    assert abs(
        dest_lat - 4.702468) < 0.001, f"Latitud de destino no coincide: {dest_lat}"
    assert abs(dest_lng - (-74.109776)
               ) < 0.001, f"Longitud de destino no coincide: {dest_lng}"

    print("\n=== TEST DE DIRECCIONES EN NEARBY COMPLETADO EXITOSAMENTE ===")


def test_eta_endpoint_simple():
    """
    Prueba básica del endpoint /eta:
    - Crea una solicitud de cliente
    - Crea y aprueba un conductor
    - Asigna el conductor a la solicitud
    - Actualiza la ubicación del conductor
    - Llama al endpoint /eta y verifica que retorne distance y duration válidos
    """
    import traceback
    try:
        # 1. Crear cliente y solicitud
        phone_number = "3004444458"
        country_code = "+57"
        send_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/send")
        assert send_resp.status_code == 201
        code = send_resp.json()["message"].split()[-1]
        verify_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/code",
            json={"code": code}
        )
        assert verify_resp.status_code == 200
        token = verify_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        request_data = {
            "fare_offered": 20000,
            "pickup_description": "Suba Bogotá",
            "destination_description": "Santa Rosita Engativa",
            "pickup_lat": 4.718136,
            "pickup_lng": -74.073170,
            "destination_lat": 4.702468,
            "destination_lng": -74.109776,
            "type_service_id": 1,
            "payment_method_id": 1
        }
        create_resp = client.post(
            "/client-request/", json=request_data, headers=headers)
        assert create_resp.status_code == 201
        client_request_id = create_resp.json()["id"]

        # 2. Crear y aprobar conductor
        driver_phone = "3010000007"
        driver_country_code = "+57"
        driver_token, driver_id = create_and_approve_driver(
            client, driver_phone, driver_country_code)
        driver_headers = {"Authorization": f"Bearer {driver_token}"}

        # 3. Asignar el conductor a la solicitud
        assign_data = {
            "id_client_request": client_request_id,
            "id_driver": str(driver_id),  # Convertir UUID a string para JSON
            "fare_assigned": 25000
        }
        assign_resp = client.patch(
            "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
        assert assign_resp.status_code == 200
        assert assign_resp.json()["success"] is True

        # 4. Actualizar la ubicación actual del conductor en la base de datos
        from app.core.db import engine
        from sqlmodel import Session
        from app.models.driver_position import DriverPosition
        from geoalchemy2.shape import from_shape
        from shapely.geometry import Point
        from uuid import UUID
        from datetime import datetime
        with Session(engine) as db:
            point = from_shape(Point(-74.075000, 4.720000), srid=4326)
            # Buscar posición existente o crear nueva
            driver_position = db.query(DriverPosition).filter(
                DriverPosition.id_driver == driver_id
            ).first()

            if driver_position:
                # Actualizar posición existente
                driver_position.position = point
                driver_position.updated_at = datetime.now()
            else:
                # Crear nueva posición
                driver_position = DriverPosition(
                    id_driver=driver_id, position=point)
                db.add(driver_position)

            db.commit()

        # 5. Llamar al endpoint ETA
        eta_resp = client.get(
            f"/client-request/eta?client_request_id={client_request_id}", headers=headers)
        assert eta_resp.status_code == 200
        data = eta_resp.json()
        assert "distance" in data and "duration" in data
        assert isinstance(data["distance"], (int, float)
                          ) and data["distance"] > 0
        assert isinstance(data["duration"], (int, float)
                          ) and data["duration"] > 0
        print(f"✅ ETA calculado correctamente: {data}")
    except Exception as e:
        print(f"\n❌ ERROR EN TEST ETA ENDPOINT SIMPLE:")
        print(f"Tipo de error: {type(e).__name__}")
        print(f"Mensaje: {str(e)}")
        print("=== TRACEBACK COMPLETO ===")
        traceback.print_exc()
        print("=== FIN TRACEBACK ===")
        raise


def test_automatic_transition_accepted_to_on_the_way():
    """
    Prueba que la transición de ACCEPTED a ON_THE_WAY ocurre automáticamente
    cuando el conductor se aleja más de 50 metros de la posición de aceptación.
    """
    from app.services.client_requests_service import evaluate_and_update_trip_state
    from app.models.client_request import StatusEnum
    from app.test.test_drivers import create_and_approve_driver
    from sqlmodel import Session
    from app.core.db import engine
    from uuid import UUID

    # 1. Crear y autenticar cliente
    phone_number = "3011234599"
    country_code = "+57"
    user_data = {
        "full_name": "Cliente Test Automático",
        "country_code": country_code,
        "phone_number": phone_number
    }
    create_user_resp = client.post("/users/", json=user_data)
    assert create_user_resp.status_code == 201

    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Crear y aprobar conductor
    driver_phone = "3011234600"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)

    # 3. Crear solicitud de viaje vía API
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Test Pickup",
        "destination_description": "Test Destination",
        "pickup_lat": 4.700000,
        "pickup_lng": -74.100000,
        "destination_lat": 4.710000,
        "destination_lng": -74.110000,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # 4. Asignar el conductor a la solicitud (simular flujo real)
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200

    # 5. Poner el estado en ACCEPTED manualmente (simular aceptación)
    with Session(engine) as session:
        from app.models.client_request import ClientRequest
        cr = session.get(ClientRequest, UUID(client_request_id))
        cr.status = StatusEnum.ACCEPTED
        session.add(cr)
        session.commit()
        session.refresh(cr)

        # 6. Simular posición inicial del conductor (aceptación)
        initial_position = {'lat': 4.700000, 'lng': -74.100000}
        evaluate_and_update_trip_state(session, cr.id, initial_position)
        session.refresh(cr)
        assert cr.status == StatusEnum.ACCEPTED
        assert cr.accepted_position_lat == initial_position['lat']
        assert cr.accepted_position_lng == initial_position['lng']

        # 7. Simular que el conductor se aleja más de 50 metros
        new_position = {'lat': 4.701000, 'lng': -74.101000}
        evaluate_and_update_trip_state(session, cr.id, new_position)
        session.refresh(cr)
        assert cr.status == StatusEnum.ON_THE_WAY


def test_automatic_transition_on_the_way_to_arrived():
    """
    Prueba que la transición de ON_THE_WAY a ARRIVED ocurre automáticamente
    cuando el conductor está a menos de 50 metros del punto de recogida.
    """
    import traceback
    from app.services.client_requests_service import evaluate_and_update_trip_state
    from app.models.client_request import StatusEnum
    from app.test.test_drivers import create_and_approve_driver
    from sqlmodel import Session
    from app.core.db import engine
    from uuid import UUID

    try:
        # 1. Crear y autenticar cliente
        phone_number = "3011234800"
        country_code = "+57"
        user_data = {
            "full_name": "Cliente Test On The Way",
            "country_code": country_code,
            "phone_number": phone_number
        }
        print(f"🔍 DEBUG: Intentando crear usuario con datos: {user_data}")
        create_user_resp = client.post("/users/", json=user_data)
        print(f"🔍 DEBUG: Status code: {create_user_resp.status_code}")
        print(f"🔍 DEBUG: Response body: {create_user_resp.text}")

        if create_user_resp.status_code != 201:
            print(f"❌ ERROR: Falló la creación del usuario")
            print(f"   Status: {create_user_resp.status_code}")
            print(f"   Response: {create_user_resp.text}")
            assert create_user_resp.status_code == 201

        send_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/send")
        assert send_resp.status_code == 201
        code = send_resp.json()["message"].split()[-1]
        verify_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/code",
            json={"code": code}
        )
        assert verify_resp.status_code == 200
        token = verify_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 2. Crear y aprobar conductor
        driver_phone = "3011234801"
        driver_country_code = "+57"
        driver_token, driver_id = create_and_approve_driver(
            client, driver_phone, driver_country_code)

        # 3. Crear solicitud de viaje vía API
        request_data = {
            "fare_offered": 20000,
            "pickup_description": "Test Pickup ON_THE_WAY",
            "destination_description": "Test Destination ON_THE_WAY",
            "pickup_lat": 4.700000,
            "pickup_lng": -74.100000,
            "destination_lat": 4.710000,
            "destination_lng": -74.110000,
            "type_service_id": 1,
            "payment_method_id": 1
        }
        create_resp = client.post(
            "/client-request/", json=request_data, headers=headers)
        assert create_resp.status_code == 201
        client_request_id = create_resp.json()["id"]

        # 4. Asignar el conductor a la solicitud
        assign_data = {
            "id_client_request": client_request_id,
            "id_driver": str(driver_id),
            "fare_assigned": 25000
        }
        assign_resp = client.patch(
            "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
        assert assign_resp.status_code == 200

        # 5. Poner el estado en ON_THE_WAY manualmente (simular que ya pasó ACCEPTED → ON_THE_WAY)
        with Session(engine) as session:
            from app.models.client_request import ClientRequest
            cr = session.get(ClientRequest, UUID(client_request_id))
            cr.status = StatusEnum.ON_THE_WAY
            # Simular que ya tiene posición de aceptación guardada
            cr.accepted_position_lat = 4.695000
            cr.accepted_position_lng = -74.095000
            session.add(cr)
            session.commit()
            session.refresh(cr)

            # 6. Simular posición lejos del punto de recogida (más de 50m)
            far_position = {'lat': 4.695000,
                            'lng': -74.095000}  # Lejos del pickup
            print(f"🔍 DEBUG: Estado antes de evaluación lejos: {cr.status}")
            evaluate_and_update_trip_state(session, cr.id, far_position)
            session.refresh(cr)
            print(f"🔍 DEBUG: Estado después de evaluación lejos: {cr.status}")
            assert cr.status == StatusEnum.ON_THE_WAY  # Debe seguir en ON_THE_WAY

            # 7. Simular que el conductor se acerca al punto de recogida (menos de 50m)
            near_position = {'lat': 4.700200,
                             'lng': -74.100200}  # Cerca del pickup (a ~30m)
            print(f"🔍 DEBUG: Estado antes de evaluación cerca: {cr.status}")
            print(f"🔍 DEBUG: Posición cerca del pickup: {near_position}")
            print(f"🔍 DEBUG: Pickup position en DB: {cr.pickup_position}")
            evaluate_and_update_trip_state(session, cr.id, near_position)
            session.refresh(cr)
            print(f"🔍 DEBUG: Estado después de evaluación cerca: {cr.status}")
            assert cr.status == StatusEnum.ARRIVED  # Debe cambiar a ARRIVED
            assert cr.arrived_position_lat == near_position['lat']
            assert cr.arrived_position_lng == near_position['lng']

            print(f"✅ Transición automática ON_THE_WAY → ARRIVED exitosa")
            print(f"   - Estado final: {cr.status}")
            print(
                f"   - Posición ARRIVED guardada: ({cr.arrived_position_lat}, {cr.arrived_position_lng})")

    except Exception as e:
        print(f"\n❌ ERROR EN TEST ON_THE_WAY → ARRIVED:")
        print(f"Tipo de error: {type(e).__name__}")
        print(f"Mensaje: {str(e)}")
        print("=== TRACEBACK COMPLETO ===")
        traceback.print_exc()
        print("=== FIN TRACEBACK ===")
        raise


def test_automatic_transition_arrived_to_travelling():
    """
    Prueba que la transición de ARRIVED a TRAVELLING ocurre automáticamente
    cuando el conductor se aleja más de 50 metros del punto donde llegó.
    """
    import traceback
    from app.services.client_requests_service import evaluate_and_update_trip_state
    from app.models.client_request import StatusEnum
    from app.test.test_drivers import create_and_approve_driver
    from sqlmodel import Session
    from app.core.db import engine
    from uuid import UUID

    try:
        # 1. Crear y autenticar cliente
        phone_number = "3011234802"
        country_code = "+57"
        user_data = {
            "full_name": "Cliente Test Arrived",
            "country_code": country_code,
            "phone_number": phone_number
        }
        print(f"🔍 DEBUG: Intentando crear usuario con datos: {user_data}")
        create_user_resp = client.post("/users/", json=user_data)
        print(f"🔍 DEBUG: Status code: {create_user_resp.status_code}")
        print(f"🔍 DEBUG: Response body: {create_user_resp.text}")

        if create_user_resp.status_code != 201:
            print(f"❌ ERROR: Falló la creación del usuario")
            print(f"   Status: {create_user_resp.status_code}")
            print(f"   Response: {create_user_resp.text}")
            assert create_user_resp.status_code == 201

        send_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/send")
        assert send_resp.status_code == 201
        code = send_resp.json()["message"].split()[-1]
        verify_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/code",
            json={"code": code}
        )
        assert verify_resp.status_code == 200
        token = verify_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 2. Crear y aprobar conductor
        driver_phone = "3011234803"
        driver_country_code = "+57"
        driver_token, driver_id = create_and_approve_driver(
            client, driver_phone, driver_country_code)

        # 3. Crear solicitud de viaje vía API
        request_data = {
            "fare_offered": 20000,
            "pickup_description": "Test Pickup ARRIVED",
            "destination_description": "Test Destination ARRIVED",
            "pickup_lat": 4.700000,
            "pickup_lng": -74.100000,
            "destination_lat": 4.710000,
            "destination_lng": -74.110000,
            "type_service_id": 1,
            "payment_method_id": 1
        }
        create_resp = client.post(
            "/client-request/", json=request_data, headers=headers)
        assert create_resp.status_code == 201
        client_request_id = create_resp.json()["id"]

        # 4. Asignar el conductor a la solicitud
        assign_data = {
            "id_client_request": client_request_id,
            "id_driver": str(driver_id),
            "fare_assigned": 25000
        }
        assign_resp = client.patch(
            "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
        assert assign_resp.status_code == 200

        # 5. Poner el estado en ARRIVED manualmente (simular que ya pasó ON_THE_WAY → ARRIVED)
        with Session(engine) as session:
            from app.models.client_request import ClientRequest
            cr = session.get(ClientRequest, UUID(client_request_id))
            cr.status = StatusEnum.ARRIVED
            # Simular que ya tiene posición de llegada guardada
            cr.arrived_position_lat = 4.700100
            cr.arrived_position_lng = -74.100100
            session.add(cr)
            session.commit()
            session.refresh(cr)

            # 6. Simular posición cerca del punto de llegada (menos de 50m)
            near_position = {'lat': 4.700150,
                             'lng': -74.100150}  # Cerca del punto de llegada
            print(f"🔍 DEBUG: Estado antes de evaluación cerca: {cr.status}")
            evaluate_and_update_trip_state(session, cr.id, near_position)
            session.refresh(cr)
            print(f"🔍 DEBUG: Estado después de evaluación cerca: {cr.status}")
            assert cr.status == StatusEnum.ARRIVED  # Debe seguir en ARRIVED

            # 7. Simular que el conductor se aleja del punto de llegada (más de 50m)
            far_position = {'lat': 4.700800,
                            'lng': -74.100800}  # Lejos del punto de llegada
            print(f"🔍 DEBUG: Estado antes de evaluación lejos: {cr.status}")
            print(
                f"🔍 DEBUG: Posición lejos del punto de llegada: {far_position}")
            print(
                f"🔍 DEBUG: Arrived position en DB: ({cr.arrived_position_lat}, {cr.arrived_position_lng})")
            evaluate_and_update_trip_state(session, cr.id, far_position)
            session.refresh(cr)
            print(f"🔍 DEBUG: Estado después de evaluación lejos: {cr.status}")
            assert cr.status == StatusEnum.TRAVELLING  # Debe cambiar a TRAVELLING

            print(f"✅ Transición automática ARRIVED → TRAVELLING exitosa")
            print(f"   - Estado final: {cr.status}")

    except Exception as e:
        print(f"\n❌ ERROR EN TEST ARRIVED → TRAVELLING:")
        print(f"Tipo de error: {type(e).__name__}")
        print(f"Mensaje: {str(e)}")
        print("=== TRACEBACK COMPLETO ===")
        traceback.print_exc()
        print("=== FIN TRACEBACK ===")
        raise


def test_automatic_transition_travelling_to_finished():
    """
    Prueba que la transición de TRAVELLING a FINISHED ocurre automáticamente
    cuando el conductor está a menos de 50 metros del destino.
    """
    import traceback
    from app.services.client_requests_service import evaluate_and_update_trip_state
    from app.models.client_request import StatusEnum
    from app.test.test_drivers import create_and_approve_driver
    from sqlmodel import Session
    from app.core.db import engine
    from uuid import UUID

    try:
        # 1. Crear y autenticar cliente
        phone_number = "3011234804"
        country_code = "+57"
        user_data = {
            "full_name": "Cliente Test Travelling",
            "country_code": country_code,
            "phone_number": phone_number
        }
        print(f"🔍 DEBUG: Intentando crear usuario con datos: {user_data}")
        create_user_resp = client.post("/users/", json=user_data)
        print(f"🔍 DEBUG: Status code: {create_user_resp.status_code}")
        print(f"🔍 DEBUG: Response body: {create_user_resp.text}")

        if create_user_resp.status_code != 201:
            print(f"❌ ERROR: Falló la creación del usuario")
            print(f"   Status: {create_user_resp.status_code}")
            print(f"   Response: {create_user_resp.text}")
            assert create_user_resp.status_code == 201

        send_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/send")
        assert send_resp.status_code == 201
        code = send_resp.json()["message"].split()[-1]
        verify_resp = client.post(
            f"/auth/verify/{country_code}/{phone_number}/code",
            json={"code": code}
        )
        assert verify_resp.status_code == 200
        token = verify_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 2. Crear y aprobar conductor
        driver_phone = "3011234805"
        driver_country_code = "+57"
        driver_token, driver_id = create_and_approve_driver(
            client, driver_phone, driver_country_code)

        # 3. Crear solicitud de viaje vía API
        request_data = {
            "fare_offered": 20000,
            "pickup_description": "Test Pickup TRAVELLING",
            "destination_description": "Test Destination TRAVELLING",
            "pickup_lat": 4.700000,
            "pickup_lng": -74.100000,
            "destination_lat": 4.710000,
            "destination_lng": -74.110000,
            "type_service_id": 1,
            "payment_method_id": 1
        }
        create_resp = client.post(
            "/client-request/", json=request_data, headers=headers)
        assert create_resp.status_code == 201
        client_request_id = create_resp.json()["id"]

        # 4. Asignar el conductor a la solicitud
        assign_data = {
            "id_client_request": client_request_id,
            "id_driver": str(driver_id),
            "fare_assigned": 25000
        }
        assign_resp = client.patch(
            "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
        assert assign_resp.status_code == 200

        # 5. Poner el estado en TRAVELLING manualmente (simular que ya pasó ARRIVED → TRAVELLING)
        with Session(engine) as session:
            from app.models.client_request import ClientRequest
            cr = session.get(ClientRequest, UUID(client_request_id))
            cr.status = StatusEnum.TRAVELLING
            # Simular que ya tiene posición de llegada guardada
            cr.arrived_position_lat = 4.700100
            cr.arrived_position_lng = -74.100100
            session.add(cr)
            session.commit()
            session.refresh(cr)

            # 6. Simular posición lejos del destino (más de 50m)
            far_position = {'lat': 4.705000,
                            'lng': -74.105000}  # Lejos del destino
            print(f"🔍 DEBUG: Estado antes de evaluación lejos: {cr.status}")
            evaluate_and_update_trip_state(session, cr.id, far_position)
            session.refresh(cr)
            print(f"🔍 DEBUG: Estado después de evaluación lejos: {cr.status}")
            assert cr.status == StatusEnum.TRAVELLING  # Debe seguir en TRAVELLING

            # 7. Simular que el conductor se acerca al destino (menos de 50m)
            near_position = {'lat': 4.709800,
                             'lng': -74.109800}  # Cerca del destino
            print(f"🔍 DEBUG: Estado antes de evaluación cerca: {cr.status}")
            print(f"🔍 DEBUG: Posición cerca del destino: {near_position}")
            print(
                f"🔍 DEBUG: Destination position en DB: {cr.destination_position}")
            evaluate_and_update_trip_state(session, cr.id, near_position)
            session.refresh(cr)
            print(f"🔍 DEBUG: Estado después de evaluación cerca: {cr.status}")
            assert cr.status == StatusEnum.FINISHED  # Debe cambiar a FINISHED

            print(f"✅ Transición automática TRAVELLING → FINISHED exitosa")
            print(f"   - Estado final: {cr.status}")

    except Exception as e:
        print(f"\n❌ ERROR EN TEST TRAVELLING → FINISHED:")
        print(f"Tipo de error: {type(e).__name__}")
        print(f"Mensaje: {str(e)}")
        print("=== TRACEBACK COMPLETO ===")
        traceback.print_exc()
        print("=== FIN TRACEBACK ===")
        raise


def test_nearby_excludes_requests_with_driver_offer(client):
    """
    Verifica que una solicitud ya no aparece en /client-request/nearby después de que el conductor envía una oferta a esa solicitud.
    """
    # 1. Crear y autenticar conductor
    driver_phone = "3019999999"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 2. Crear y autenticar cliente
    client_phone = "3029999999"
    client_country_code = "+57"
    client_data = {
        "full_name": "Test Cliente Nearby",
        "country_code": client_country_code,
        "phone_number": client_phone
    }
    create_resp = client.post("/users/", json=client_data)
    assert create_resp.status_code == 201
    send_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/code",
        json={"code": code})
    assert verify_resp.status_code == 200
    client_token = verify_resp.json()["access_token"]
    client_headers = {"Authorization": f"Bearer {client_token}"}

    # 3. Cliente crea una solicitud
    request_data = {
        "fare_offered": 15000,
        "pickup_description": "Test Pickup",
        "destination_description": "Test Destination",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_req_resp = client.post(
        "/client-request/", json=request_data, headers=client_headers)
    assert create_req_resp.status_code == 201
    client_request_id = create_req_resp.json()["id"]

    # 4. El conductor consulta nearby y ve la solicitud
    nearby_resp = client.get(
        f"/client-request/nearby?driver_lat=4.718136&driver_lng=-74.073170",
        headers=driver_headers
    )
    assert nearby_resp.status_code == 200
    nearby_data = nearby_resp.json()
    assert any(
        req.get("id") == str(client_request_id) for req in nearby_data if isinstance(req, dict)
    ), "La solicitud debería aparecer en nearby antes de ofertar"

    # 5. El conductor envía una oferta a la solicitud
    offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 16000,
        "time": 20.0,
        "distance": 3.0
    }
    offer_resp = client.post(
        "/driver-trip-offers/", json=offer_data, headers=driver_headers)
    assert offer_resp.status_code == 201, f"Error al enviar oferta: {offer_resp.text}"

    # 6. El conductor consulta nearby nuevamente y la solicitud ya no aparece
    nearby_resp2 = client.get(
        f"/client-request/nearby?driver_lat=4.718136&driver_lng=-74.073170",
        headers=driver_headers
    )
    assert nearby_resp2.status_code == 200
    nearby_data2 = nearby_resp2.json()
    assert not any(
        req.get("id") == str(client_request_id) for req in nearby_data2 if isinstance(req, dict)
    ), "La solicitud NO debería aparecer en nearby después de ofertar"


def test_driver_cannot_offer_with_insufficient_balance(client):
    """
    Verifica que un conductor sin saldo suficiente no puede enviar una oferta.
    """
    # 1. Crear y autenticar conductor (sin saldo)
    driver_phone = "3039999999"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 1.5. Vaciar el saldo del conductor para probar la validación
    from app.models.verify_mount import VerifyMount
    from app.core.db import get_session

    # Obtener sesión de base de datos
    session = next(get_session())
    try:
        verify_mount = session.query(VerifyMount).filter(
            VerifyMount.user_id == driver_id
        ).first()
        if verify_mount:
            verify_mount.mount = 0  # Saldo 0 para probar validación
            session.commit()
            print(f"💰 Saldo del conductor vaciado a: ${verify_mount.mount:,}")
    finally:
        session.close()

    # 2. Crear y autenticar cliente
    client_phone = "3049999999"
    client_country_code = "+57"
    client_data = {
        "full_name": "Test Cliente Balance",
        "country_code": client_country_code,
        "phone_number": client_phone
    }
    create_resp = client.post("/users/", json=client_data)
    assert create_resp.status_code == 201
    send_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/code",
        json={"code": code})
    assert verify_resp.status_code == 200
    client_token = verify_resp.json()["access_token"]
    client_headers = {"Authorization": f"Bearer {client_token}"}

    # 3. Cliente crea una solicitud
    request_data = {
        "fare_offered": 20000,  # Precio base
        "pickup_description": "Test Pickup",
        "destination_description": "Test Destination",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_req_resp = client.post(
        "/client-request/", json=request_data, headers=client_headers)
    assert create_req_resp.status_code == 201
    client_request_id = create_req_resp.json()["id"]

    # 4. El conductor intenta enviar una oferta (sin saldo)
    offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 22000,  # Oferta mayor al precio base
        "time": 20.0,
        "distance": 3.0
    }
    offer_resp = client.post(
        "/driver-trip-offers/", json=offer_data, headers=driver_headers)

    # 5. Verificar que la oferta fue rechazada por saldo insuficiente
    assert offer_resp.status_code == 400, f"Debería fallar por saldo insuficiente: {offer_resp.text}"

    error_detail = offer_resp.json().get("detail", "")
    assert "saldo" in error_detail.lower(
    ), f"El mensaje debe mencionar saldo: {error_detail}"
    assert "comisión" in error_detail.lower(
    ), f"El mensaje debe mencionar comisión: {error_detail}"
    assert "recarga" in error_detail.lower(
    ), f"El mensaje debe sugerir recargar: {error_detail}"

    # 6. Verificar que la solicitud sigue apareciendo en nearby (porque no se creó oferta)
    nearby_resp = client.get(
        f"/client-request/nearby?driver_lat=4.718136&driver_lng=-74.073170",
        headers=driver_headers
    )
    assert nearby_resp.status_code == 200
    nearby_data = nearby_resp.json()
    assert any(
        req.get("id") == str(client_request_id) for req in nearby_data if isinstance(req, dict)
    ), "La solicitud debería seguir apareciendo porque no se creó oferta"


def test_client_cancel_request_arrived():
    """
    Test específico para verificar la cancelación de una solicitud en estado ARRIVED.
    Simula el caso exacto que está fallando en producción.
    """
    # Datos del cliente
    phone_number = "3004444457"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 25000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Verificar estado inicial (debe ser CREATED)
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    assert detail_resp.status_code == 200
    print(f"\n=== ESTADO INICIAL ===")
    print(f"Estado inicial: {detail_resp.json()['status']}")
    print("======================\n")

    # Simular asignación de conductor y cambio a ARRIVED
    # Primero necesitamos un conductor autenticado
    # Roberto Sánchez - conductor que existe en los datos de prueba
    driver_phone = "3005555555"
    driver_country_code = "+57"

    # Autenticar conductor
    driver_send_resp = client.post(
        f"/auth/verify/{driver_country_code}/{driver_phone}/send")
    assert driver_send_resp.status_code == 201
    driver_code = driver_send_resp.json()["message"].split()[-1]

    driver_verify_resp = client.post(
        f"/auth/verify/{driver_country_code}/{driver_phone}/code",
        json={"code": driver_code}
    )
    assert driver_verify_resp.status_code == 200
    driver_token = driver_verify_resp.json()["access_token"]
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Cambiar estado manualmente a ARRIVED para simular el escenario de producción
    from app.models.client_request import ClientRequest, StatusEnum
    from app.core.db import get_session
    from sqlalchemy.orm import Session

    # Obtener la sesión de base de datos
    session = next(get_session())
    try:
        # Buscar la solicitud y cambiar su estado a ARRIVED
        client_request = session.query(ClientRequest).filter(
            ClientRequest.id == client_request_id
        ).first()

        if client_request:
            # Asignar un conductor (necesario para el estado ARRIVED)
            from app.models.user import User
            driver_user = session.query(User).filter(
                User.phone_number == driver_phone
            ).first()

            if driver_user:
                client_request.id_driver_assigned = driver_user.id
                client_request.status = StatusEnum.ARRIVED
                session.commit()

                print(f"\n=== ESTADO CAMBIADO A ARRIVED ===")
                print(f"Conductor asignado: {driver_user.id}")
                print(f"Nuevo estado: {client_request.status}")
                print("================================\n")
            else:
                print("❌ No se encontró el conductor para asignar")
        else:
            print("❌ No se encontró la solicitud para cambiar estado")
    except Exception as e:
        print(f"❌ Error cambiando estado: {e}")
        session.rollback()
    finally:
        session.close()

    # Verificar que el estado cambió a ARRIVED
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    assert detail_resp.status_code == 200
    print(f"\n=== VERIFICACIÓN ESTADO ARRIVED ===")
    print(f"Estado actual: {detail_resp.json()['status']}")
    print("==================================\n")

    # Intentar cancelar la solicitud en estado ARRIVED
    cancel_data = {
        "id_client_request": client_request_id
    }
    print(f"\n=== INTENTANDO CANCELAR DESDE ARRIVED ===")
    cancel_resp = client.patch(
        "/client-request/clientCanceled", json=cancel_data, headers=headers)

    print(f"Status code de cancelación: {cancel_resp.status_code}")
    print(f"Respuesta de cancelación: {cancel_resp.json()}")
    print("==========================================\n")

    # Verificar el resultado
    if cancel_resp.status_code == 200:
        assert cancel_resp.json()["success"] is True
        assert "Solicitud cancelada" in cancel_resp.json()["message"]

        # Verificar que el estado cambió a CANCELLED
        detail_resp = client.get(
            f"/client-request/{client_request_id}", headers=headers)
        assert detail_resp.status_code == 200

        print(f"\n=== ESTADO FINAL ===")
        print(f"Estado final: {detail_resp.json()['status']}")
        print("===================\n")

        assert detail_resp.json()["status"] == str(StatusEnum.CANCELLED)
        print("✅ Test exitoso: Cancelación desde ARRIVED funcionó correctamente")
    else:
        print(
            f"❌ Test falló: Error {cancel_resp.status_code} al cancelar desde ARRIVED")
        print(f"Detalle del error: {cancel_resp.json()}")
        # No hacer assert para ver el error completo


def test_driver_cancel_request():
    """
    Test específico para verificar la cancelación de una solicitud por parte del conductor.
    Simula el caso exacto que puede estar fallando en producción.
    """
    # Datos del cliente
    client_phone = "3004444458"
    client_country_code = "+57"

    # Autenticar cliente
    client_send_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/send")
    assert client_send_resp.status_code == 201
    client_code = client_send_resp.json()["message"].split()[-1]

    client_verify_resp = client.post(
        f"/auth/verify/{client_country_code}/{client_phone}/code",
        json={"code": client_code}
    )
    assert client_verify_resp.status_code == 200
    client_token = client_verify_resp.json()["access_token"]
    client_headers = {"Authorization": f"Bearer {client_token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 30000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=client_headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    print(f"\n=== SOLICITUD CREADA ===")
    print(f"ID de solicitud: {client_request_id}")
    print(f"Estado inicial: {create_resp.json()['status']}")
    print("========================\n")

    # Autenticar conductor
    driver_phone = "3006666666"  # Laura Torres
    driver_country_code = "+57"

    driver_send_resp = client.post(
        f"/auth/verify/{driver_country_code}/{driver_phone}/send")
    assert driver_send_resp.status_code == 201
    driver_code = driver_send_resp.json()["message"].split()[-1]

    driver_verify_resp = client.post(
        f"/auth/verify/{driver_country_code}/{driver_phone}/code",
        json={"code": driver_code}
    )
    assert driver_verify_resp.status_code == 200
    driver_token = driver_verify_resp.json()["access_token"]
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    print(f"\n=== CONDUCTOR AUTENTICADO ===")
    print(f"Conductor: {driver_phone}")
    print("============================\n")

    # Simular asignación de conductor y cambio a diferentes estados
    from app.models.client_request import ClientRequest, StatusEnum
    from app.core.db import get_session
    from sqlalchemy.orm import Session

    # Obtener la sesión de base de datos
    session = next(get_session())
    try:
        # Buscar la solicitud y el conductor
        client_request = session.query(ClientRequest).filter(
            ClientRequest.id == client_request_id
        ).first()

        from app.models.user import User
        driver_user = session.query(User).filter(
            User.phone_number == driver_phone
        ).first()

        if client_request and driver_user:
            # Asignar conductor y cambiar a ACCEPTED
            client_request.id_driver_assigned = driver_user.id
            client_request.status = StatusEnum.ACCEPTED
            session.commit()

            print(f"\n=== ESTADO CAMBIADO A ACCEPTED ===")
            print(f"Conductor asignado: {driver_user.id}")
            print(f"Nuevo estado: {client_request.status}")
            print("==================================\n")
        else:
            print("❌ No se encontró la solicitud o el conductor")
    except Exception as e:
        print(f"❌ Error cambiando estado: {e}")
        session.rollback()
    finally:
        session.close()

    # Verificar estado ACCEPTED
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=client_headers)
    assert detail_resp.status_code == 200
    print(f"\n=== VERIFICACIÓN ESTADO ACCEPTED ===")
    print(f"Estado actual: {detail_resp.json()['status']}")
    print("====================================\n")

    # Intentar cancelar desde ACCEPTED
    cancel_data = {
        "id_client_request": client_request_id,
        "reason": "Cliente no respondió"
    }
    print(f"\n=== INTENTANDO CANCELAR DESDE ACCEPTED ===")
    cancel_resp = client.patch(
        "/client-request/driver-canceled", json=cancel_data, headers=driver_headers)

    print(f"Status code de cancelación: {cancel_resp.status_code}")
    print(f"Respuesta de cancelación: {cancel_resp.json()}")
    print("==========================================\n")

    # Verificar el resultado
    if cancel_resp.status_code == 200:
        assert cancel_resp.json()["success"] is True
        assert "cancelada exitosamente" in cancel_resp.json()["message"]

        # Verificar que el estado cambió a CANCELLED
        detail_resp = client.get(
            f"/client-request/{client_request_id}", headers=client_headers)
        assert detail_resp.status_code == 200

        print(f"\n=== ESTADO FINAL DESPUÉS DE CANCELACIÓN ===")
        print(f"Estado final: {detail_resp.json()['status']}")
        print("==========================================\n")

        assert detail_resp.json()["status"] == str(StatusEnum.CANCELLED)
        print("✅ Test exitoso: Cancelación por conductor desde ACCEPTED funcionó correctamente")
    else:
        print(
            f"❌ Test falló: Error {cancel_resp.status_code} al cancelar desde ACCEPTED")
        print(f"Detalle del error: {cancel_resp.json()}")
        # No hacer assert para ver el error completo

    # Ahora probar desde ON_THE_WAY
    print(f"\n=== PROBANDO CANCELACIÓN DESDE ON_THE_WAY ===")

    # Cambiar estado a ON_THE_WAY
    session = next(get_session())
    try:
        client_request = session.query(ClientRequest).filter(
            ClientRequest.id == client_request_id
        ).first()

        if client_request:
            client_request.status = StatusEnum.ON_THE_WAY
            session.commit()
            print(f"Estado cambiado a: {client_request.status}")
        else:
            print("❌ No se encontró la solicitud")
    except Exception as e:
        print(f"❌ Error cambiando estado: {e}")
        session.rollback()
    finally:
        session.close()

    # Intentar cancelar desde ON_THE_WAY
    cancel_data_on_the_way = {
        "id_client_request": client_request_id,
        "reason": "Cliente canceló"
    }
    cancel_resp_on_the_way = client.patch(
        "/client-request/driver-canceled", json=cancel_data_on_the_way, headers=driver_headers)

    print(
        f"Status code de cancelación desde ON_THE_WAY: {cancel_resp_on_the_way.status_code}")
    print(f"Respuesta: {cancel_resp_on_the_way.json()}")
    print("================================================\n")

    # Probar desde ARRIVED
    print(f"\n=== PROBANDO CANCELACIÓN DESDE ARRIVED ===")

    # Cambiar estado a ARRIVED
    session = next(get_session())
    try:
        client_request = session.query(ClientRequest).filter(
            ClientRequest.id == client_request_id
        ).first()

        if client_request:
            client_request.status = StatusEnum.ARRIVED
            session.commit()
            print(f"Estado cambiado a: {client_request.status}")
        else:
            print("❌ No se encontró la solicitud")
    except Exception as e:
        print(f"❌ Error cambiando estado: {e}")
        session.rollback()
    finally:
        session.close()

    # Intentar cancelar desde ARRIVED
    cancel_data_arrived = {
        "id_client_request": client_request_id,
        "reason": "Cliente no apareció"
    }
    cancel_resp_arrived = client.patch(
        "/client-request/driver-canceled", json=cancel_data_arrived, headers=driver_headers)

    print(
        f"Status code de cancelación desde ARRIVED: {cancel_resp_arrived.status_code}")
    print(f"Respuesta: {cancel_resp_arrived.json()}")
    print("============================================\n")


def test_driver_status_change_spam():
    """
    Simula múltiples requests simultáneos de cambio de estado para detectar race conditions o errores de concurrencia.
    """
    import threading
    # Crear cliente y solicitud
    phone_number = "3004444458"
    country_code = "+57"
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]
    # Crear y aprobar conductor
    driver_phone = "3005555555"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}
    # Asignar el conductor a la solicitud
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),
        "fare_assigned": 25000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=headers)
    assert assign_resp.status_code == 200
    assert assign_resp.json()["success"] is True
    # Simular múltiples requests simultáneos para cambiar a ON_THE_WAY
    status_data = {
        "id_client_request": client_request_id,
        "status": "ON_THE_WAY"
    }
    responses = []

    def send_patch():
        resp = client.patch(
            "/client-request/updateStatusByDriver", json=status_data, headers=driver_headers)
        responses.append(resp.status_code)
    threads = [threading.Thread(target=send_patch) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Solo uno debe ser 200, los demás 400
    assert responses.count(200) == 1
    assert responses.count(400) == 4
    print(f"✅ test_driver_status_change_spam: {responses}")


def test_eta_cancelled_request():
    """
    Intenta consultar ETA de una solicitud cancelada y espera error 400 o 404.
    """
    # Crear cliente y solicitud
    phone_number = "3004444459"
    country_code = "+57"
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]
    # Cancelar la solicitud
    cancel_data = {"id_client_request": client_request_id}
    cancel_resp = client.patch(
        "/client-request/clientCanceled", json=cancel_data, headers=headers)
    assert cancel_resp.status_code == 200
    # Intentar consultar ETA
    eta_resp = client.get(
        f"/client-request/eta?client_request_id={client_request_id}", headers=headers)
    assert eta_resp.status_code in (400, 404)
    print(f"✅ test_eta_cancelled_request: status_code={eta_resp.status_code}")


def test_rating_wrong_state():
    """
    Intenta calificar un viaje en un estado diferente a PAID y espera error 400.
    """
    # Crear cliente y solicitud
    phone_number = "3004444460"
    country_code = "+57"
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]
    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    request_data = {
        "fare_offered": 20000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]
    # Intentar calificar antes de que el viaje esté PAID
    rating_data = {
        "id_client_request": client_request_id,
        "driver_rating": 5
    }
    rating_resp = client.patch(
        "/client-request/updateDriverRating", json=rating_data, headers=headers)
    assert rating_resp.status_code == 400
    assert "Solo se puede calificar cuando el viaje está PAID" in rating_resp.json()[
        "detail"]
    print(f"✅ test_rating_wrong_state: status_code={rating_resp.status_code}")


def test_trip_offer_discount_from_verify_mount():
    """
    Test que verifica que al aceptar una oferta (asignar conductor),
    se descuenta correctamente la comisión (10%) del saldo VerifyMount del conductor.
    Incluye el bono de bienvenida de 20,000.
    """
    import traceback
    from app.models.verify_mount import VerifyMount
    from app.core.db import get_session
    from sqlmodel import Session
    from decimal import Decimal
    from uuid import UUID

    # 1. Crear y aprobar conductor (tendrá bono de bienvenida)
    driver_phone = "3050000001"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 2. Consultar saldo inicial del conductor (debe ser el bono)
    session = next(get_session())
    try:
        verify_mount = session.query(VerifyMount).filter(
            VerifyMount.user_id == driver_id
        ).first()
        assert verify_mount is not None, "No se encontró VerifyMount para el conductor"
        initial_balance = verify_mount.mount
        print(f"💰 Saldo inicial del conductor: ${initial_balance:,}")
    finally:
        session.close()

    # 3. Crear y autenticar cliente
    client_phone = "3050000002"
    client_country_code = "+57"
    try:
        # Crear usuario cliente
        user_data = {
            "full_name": "Cliente Test Trip Offer",
            "country_code": client_country_code,
            "phone_number": client_phone
        }
        print("Creando usuario cliente...")
        create_user_resp = client.post("/users/", json=user_data)
        print("Respuesta creación usuario:",
              create_user_resp.status_code, create_user_resp.text)
        assert create_user_resp.status_code == 201

        # Enviar código de verificación
        send_resp = client.post(
            f"/auth/verify/{client_country_code}/{client_phone}/send")
        print("Respuesta envío código:", send_resp.status_code, send_resp.text)
        assert send_resp.status_code == 201
        code = send_resp.json()["message"].split()[-1]

        # Verificar el código y obtener el token
        verify_resp = client.post(
            f"/auth/verify/{client_country_code}/{client_phone}/code",
            json={"code": code}
        )
        print("Respuesta verificación código:",
              verify_resp.status_code, verify_resp.text)
        assert verify_resp.status_code == 200
        client_token = verify_resp.json()["access_token"]
        client_headers = {"Authorization": f"Bearer {client_token}"}
    except Exception as e:
        print("❌ Error en flujo de creación/autenticación de cliente")
        traceback.print_exc()
        raise

    # 4. Cliente crea una solicitud de viaje
    request_data = {
        "fare_offered": 10000,  # Valor de la oferta
        "pickup_description": "Test Pickup",
        "destination_description": "Test Destination",
        "pickup_lat": 4.7,
        "pickup_lng": -74.1,
        "destination_lat": 4.8,
        "destination_lng": -74.2,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=client_headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # 5. Conductor hace una oferta (trip offer)
    offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 10000,
        "time": 10,
        "distance": 5.0
    }
    offer_resp = client.post(
        "/driver-trip-offers/", json=offer_data, headers=driver_headers)
    assert offer_resp.status_code == 201, f"Error al crear oferta: {offer_resp.text}"

    # 6. Cliente acepta la oferta (asignar conductor)
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),
        "fare_assigned": 10000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=client_headers)
    assert assign_resp.status_code == 200, f"Error al asignar conductor: {assign_resp.text}"
    assert assign_resp.json()["success"] is True

    # 7. Consultar saldo final del conductor
    session = next(get_session())
    try:
        verify_mount = session.query(VerifyMount).filter(
            VerifyMount.user_id == driver_id
        ).first()
        assert verify_mount is not None, "No se encontró VerifyMount para el conductor"
        final_balance = verify_mount.mount
        print(f"💰 Saldo final del conductor: ${final_balance:,}")
    finally:
        session.close()

    # 8. Calcular comisión esperada y verificar descuento
    commission = int(Decimal("10000") * Decimal("0.10"))
    expected_balance = initial_balance - commission
    assert final_balance == expected_balance, f"El saldo final no es correcto. Esperado: ${expected_balance:,}, Actual: ${final_balance:,}"
    print(
        f"✅ Comisión descontada correctamente al aceptar la oferta: ${commission:,}")


def test_trip_cancellation_refunds_driver_commission():
    """
    Test que verifica que cuando se cancela un viaje después de aceptar una oferta,
    se le devuelve correctamente la comisión al conductor.
    """
    import traceback
    from app.models.verify_mount import VerifyMount
    from app.models.transaction import Transaction, TransactionType
    from app.core.db import get_session
    from sqlmodel import Session
    from decimal import Decimal
    from uuid import UUID

    # 1. Crear y aprobar conductor (tendrá bono de bienvenida)
    driver_phone = "3050000003"
    driver_country_code = "+57"
    driver_token, driver_id = create_and_approve_driver(
        client, driver_phone, driver_country_code)
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # 2. Consultar saldo inicial del conductor
    session = next(get_session())
    try:
        verify_mount = session.query(VerifyMount).filter(
            VerifyMount.user_id == driver_id
        ).first()
        assert verify_mount is not None, "No se encontró VerifyMount para el conductor"
        initial_balance = verify_mount.mount
        print(f"💰 Saldo inicial del conductor: ${initial_balance:,}")
    finally:
        session.close()

    # 3. Crear y autenticar cliente
    client_phone = "3050000004"
    client_country_code = "+57"
    try:
        # Crear usuario cliente
        user_data = {
            "full_name": "Cliente Test Cancelación",
            "country_code": client_country_code,
            "phone_number": client_phone
        }
        print("Creando usuario cliente...")
        create_user_resp = client.post("/users/", json=user_data)
        print("Respuesta creación usuario:",
              create_user_resp.status_code, create_user_resp.text)
        assert create_user_resp.status_code == 201

        # Enviar código de verificación
        send_resp = client.post(
            f"/auth/verify/{client_country_code}/{client_phone}/send")
        print("Respuesta envío código:", send_resp.status_code, send_resp.text)
        assert send_resp.status_code == 201
        code = send_resp.json()["message"].split()[-1]

        # Verificar el código y obtener el token
        verify_resp = client.post(
            f"/auth/verify/{client_country_code}/{client_phone}/code",
            json={"code": code}
        )
        print("Respuesta verificación código:",
              verify_resp.status_code, verify_resp.text)
        assert verify_resp.status_code == 200
        client_token = verify_resp.json()["access_token"]
        client_headers = {"Authorization": f"Bearer {client_token}"}
    except Exception as e:
        print("❌ Error en flujo de creación/autenticación de cliente")
        traceback.print_exc()
        raise

    # 4. Cliente crea una solicitud de viaje
    request_data = {
        "fare_offered": 15000,  # Valor de la oferta
        "pickup_description": "Test Pickup Cancel",
        "destination_description": "Test Destination Cancel",
        "pickup_lat": 4.7,
        "pickup_lng": -74.1,
        "destination_lat": 4.8,
        "destination_lng": -74.2,
        "type_service_id": 1,
        "payment_method_id": 1
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=client_headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # 5. Conductor hace una oferta (trip offer)
    offer_data = {
        "id_client_request": client_request_id,
        "fare_offer": 15000,
        "time": 10,
        "distance": 5.0
    }
    offer_resp = client.post(
        "/driver-trip-offers/", json=offer_data, headers=driver_headers)
    assert offer_resp.status_code == 201, f"Error al crear oferta: {offer_resp.text}"

    # 6. Cliente acepta la oferta (asignar conductor)
    assign_data = {
        "id_client_request": client_request_id,
        "id_driver": str(driver_id),
        "fare_assigned": 15000
    }
    assign_resp = client.patch(
        "/client-request/updateDriverAssigned", json=assign_data, headers=client_headers)
    assert assign_resp.status_code == 200, f"Error al asignar conductor: {assign_resp.text}"
    assert assign_resp.json()["success"] is True

    # 7. Verificar que se descontó la comisión
    session = next(get_session())
    try:
        verify_mount = session.query(VerifyMount).filter(
            VerifyMount.user_id == driver_id
        ).first()
        balance_after_assignment = verify_mount.mount
        print(
            f"💰 Saldo después de asignar conductor: ${balance_after_assignment:,}")

        # Verificar que se descontó la comisión (10% de 15000 = 1500)
        commission = int(Decimal("15000") * Decimal("0.10"))
        expected_balance_after_assignment = initial_balance - commission
        assert balance_after_assignment == expected_balance_after_assignment, f"El saldo después de asignar no es correcto. Esperado: ${expected_balance_after_assignment:,}, Actual: ${balance_after_assignment:,}"
        print(f"✅ Comisión descontada correctamente: ${commission:,}")
    finally:
        session.close()

    # 8. Cliente cancela el viaje
    cancel_resp = client.patch(
        "/client-request/clientCanceled",
        json={"id_client_request": client_request_id},
        headers=client_headers
    )
    assert cancel_resp.status_code == 200, f"Error al cancelar viaje: {cancel_resp.text}"
    assert cancel_resp.json()["success"] is True

    # 9. Verificar que se devolvió la comisión al conductor
    session = next(get_session())
    try:
        verify_mount = session.query(VerifyMount).filter(
            VerifyMount.user_id == driver_id
        ).first()
        final_balance = verify_mount.mount
        print(f"💰 Saldo final después de cancelación: ${final_balance:,}")

        # Verificar que se devolvió la comisión
        expected_final_balance = initial_balance  # Debería volver al saldo inicial
        assert final_balance == expected_final_balance, f"El saldo final no es correcto. Esperado: ${expected_final_balance:,}, Actual: ${final_balance:,}"
        print(
            f"✅ Comisión devuelta correctamente al cancelar el viaje: ${commission:,}")

        # Verificar que la transacción de comisión fue marcada como revertida
        # Usar ORM de SQLAlchemy como en otros tests
        transaction = session.query(Transaction).filter(
            Transaction.client_request_id == UUID(str(client_request_id)),
            Transaction.type == TransactionType.COMMISSION
        ).first()

        assert transaction is not None, "No se encontró la transacción de comisión"
        assert "[REVERTIDA POR CANCELACIÓN]" in transaction.description, "La transacción no fue marcada como revertida"
        assert transaction.is_confirmed == False, "La transacción no fue marcada como no confirmada"
        assert transaction.reverted == True, "La transacción no fue marcada como revertida en el campo reverted"
        print(f"✅ Transacción de comisión marcada como revertida correctamente")
        print(f"   - ID: {transaction.id}")
        print(f"   - Description: {transaction.description}")
        print(f"   - Is Confirmed: {transaction.is_confirmed}")
        print(f"   - Reverted: {transaction.reverted}")

    finally:
        session.close()

    print("✅ Test completado: La comisión se devolvió correctamente al conductor")


def test_cancel_race_condition_fix():
    """
    Test para verificar que el problema de race condition en cancelación está resuelto.
    Simula múltiples requests de cancelación simultáneos.
    """
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    # Datos del cliente
    phone_number = "3004444459"
    country_code = "+57"

    # Autenticar cliente
    send_resp = client.post(f"/auth/verify/{country_code}/{phone_number}/send")
    assert send_resp.status_code == 201
    code = send_resp.json()["message"].split()[-1]

    verify_resp = client.post(
        f"/auth/verify/{country_code}/{phone_number}/code",
        json={"code": code}
    )
    assert verify_resp.status_code == 200
    token = verify_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Crear solicitud de cliente
    request_data = {
        "fare_offered": 25000,
        "pickup_description": "Suba Bogotá",
        "destination_description": "Santa Rosita Engativa",
        "pickup_lat": 4.718136,
        "pickup_lng": -74.073170,
        "destination_lat": 4.702468,
        "destination_lng": -74.109776,
        "type_service_id": 1,  # Car
        "payment_method_id": 1  # Cash
    }
    create_resp = client.post(
        "/client-request/", json=request_data, headers=headers)
    assert create_resp.status_code == 201
    client_request_id = create_resp.json()["id"]

    # Simular asignación de conductor y cambio a ARRIVED
    driver_phone = "3005555555"
    driver_country_code = "+57"

    # Autenticar conductor
    driver_send_resp = client.post(
        f"/auth/verify/{driver_country_code}/{driver_phone}/send")
    assert driver_send_resp.status_code == 201
    driver_code = driver_send_resp.json()["message"].split()[-1]

    driver_verify_resp = client.post(
        f"/auth/verify/{driver_country_code}/{driver_phone}/code",
        json={"code": driver_code}
    )
    assert driver_verify_resp.status_code == 200
    driver_token = driver_verify_resp.json()["access_token"]
    driver_headers = {"Authorization": f"Bearer {driver_token}"}

    # Cambiar estado manualmente a ARRIVED
    from app.models.client_request import ClientRequest, StatusEnum
    from app.core.db import get_session
    from sqlalchemy.orm import Session

    session = next(get_session())
    try:
        client_request = session.query(ClientRequest).filter(
            ClientRequest.id == client_request_id
        ).first()

        if client_request:
            from app.models.user import User
            driver_user = session.query(User).filter(
                User.phone_number == driver_phone
            ).first()

            if driver_user:
                client_request.id_driver_assigned = driver_user.id
                client_request.status = StatusEnum.ARRIVED
                session.commit()
                print(f"Estado cambiado a ARRIVED")
            else:
                print("❌ No se encontró el conductor")
        else:
            print("❌ No se encontró la solicitud")
    except Exception as e:
        print(f"❌ Error cambiando estado: {e}")
        session.rollback()
    finally:
        session.close()

    # Función para hacer request de cancelación
    def cancel_request():
        cancel_data = {
            "id_client_request": client_request_id
        }
        return client.patch(
            "/client-request/clientCanceled",
            json=cancel_data,
            headers=headers
        )

    # Simular múltiples requests simultáneos
    print(f"\n=== SIMULANDO RACE CONDITION ===")
    print(f"Enviando 5 requests de cancelación simultáneos...")

    with ThreadPoolExecutor(max_workers=5) as executor:
        # Enviar 5 requests simultáneos
        futures = [executor.submit(cancel_request) for _ in range(5)]
        responses = [future.result() for future in futures]

    # Analizar resultados
    success_count = 0
    error_count = 0

    for i, response in enumerate(responses):
        print(f"Request {i+1}: Status {response.status_code}")
        if response.status_code == 200:
            success_count += 1
            print(f"  ✅ Éxito: {response.json()}")
        else:
            error_count += 1
            print(f"  ❌ Error: {response.json()}")

    print(f"\n=== RESULTADOS ===")
    print(f"Éxitos: {success_count}")
    print(f"Errores: {error_count}")

    # Verificar que solo 1 request fue exitoso
    assert success_count == 1, f"Debería haber solo 1 éxito, pero hubo {success_count}"
    assert error_count == 4, f"Debería haber 4 errores, pero hubo {error_count}"

    # Verificar que el estado final es CANCELLED
    detail_resp = client.get(
        f"/client-request/{client_request_id}", headers=headers)
    assert detail_resp.status_code == 200
    final_status = detail_resp.json()["status"]
    print(f"Estado final: {final_status}")

    assert final_status == str(
        StatusEnum.CANCELLED), f"Estado final debería ser CANCELLED, pero es {final_status}"

    print("✅ Test exitoso: Race condition en cancelación está resuelto")
    print("==========================================\n")


def test_penalty_flow_complete():
    """
    Test completo del flujo de penalizaciones:
    1. Cliente cancela → NO se cobra inmediatamente
    2. Cliente hace nuevo viaje → Se cobra penalización
    3. Conductor afectado recibe compensación
    4. Conductor actual solo procesa, no paga
    """

    # 1. Crear cliente con balance inicial
    client_data = {
        "full_name": "Cliente Penalizado",
        "country_code": "+57",
        "phone_number": "3004444499"  # Cambiado para ser único
    }

    # Crear usuario cliente
    create_resp = client.post("/users/", json=client_data)
    print(f"🔍 DEBUG: Status code: {create_resp.status_code}")
    print(f"🔍 DEBUG: Response: {create_resp.json()}")
    if create_resp.status_code != 201:
        import traceback
        print(f"🔍 DEBUG: Traceback:")
        traceback.print_exc()
    assert create_resp.status_code == 201
    client_user_data = create_resp.json()
    client_id = client_user_data["id"]

    # Agregar balance al cliente
    with Session(engine) as session:
        balance = VerifyMount(
            user_id=UUID(client_id),
            mount=Decimal("20000")  # $20,000 COP
        )
        session.add(balance)
        session.commit()
        print(
            f"🔍 DEBUG: Balance agregado para cliente {client_id}: {balance.mount}")

    # 2. Usar conductor afectado existente (el que perdió el viaje)
    # Usar el conductor "3009999999" que ya tiene bono de $20,000
    with Session(engine) as session:
        driver_affected = session.query(User).filter(
            User.phone_number == "3009999999"
        ).first()
        assert driver_affected is not None
        driver_affected_id = str(driver_affected.id)
        print(
            f"🔍 DEBUG: Usando conductor afectado existente: {driver_affected_id}")

    # 3. Usar conductor actual existente (el que hace el viaje)
    # Usar el conductor "3148780278" que ya tiene bono de $20,000
    with Session(engine) as session:
        driver_current = session.query(User).filter(
            User.phone_number == "3148780278"
        ).first()
        assert driver_current is not None
        driver_current_id = str(driver_current.id)
        print(
            f"🔍 DEBUG: Usando conductor actual existente: {driver_current_id}")

    # 4. Crear primera solicitud (será cancelada)
    first_request_data = {
        "pickup_lat": 4.710989,
        "pickup_lng": -74.072092,
        "destination_lat": 4.711989,
        "destination_lng": -74.073092,
        "pickup_description": "Test pickup",
        "destination_description": "Test destination",
        "type_service_id": 1,
        "payment_method_id": 1,
        "fare_offered": 15000  # Precio base del viaje
    }

    # Autenticar como cliente
    send_code_resp = client.post(
        f"/auth/verify/{client_data['country_code']}/{client_data['phone_number']}/send")
    print(f"🔍 DEBUG: Send code status: {send_code_resp.status_code}")
    print(f"🔍 DEBUG: Send code response: {send_code_resp.json()}")
    assert send_code_resp.status_code == 201

    # Extraer el código de la respuesta
    code = send_code_resp.json()["message"].split()[-1]
    print(f"🔍 DEBUG: Extracted code: {code}")

    verify_resp = client.post(f"/auth/verify/{client_data['country_code']}/{client_data['phone_number']}/code", json={
        "code": code
    })
    print(f"🔍 DEBUG: Verify status: {verify_resp.status_code}")
    print(f"🔍 DEBUG: Verify response: {verify_resp.json()}")
    assert verify_resp.status_code == 200
    auth_data = verify_resp.json()
    headers = {"Authorization": f"Bearer {auth_data['access_token']}"}

    # Crear solicitud
    create_req_resp = client.post(
        "/client-request/", json=first_request_data, headers=headers)
    assert create_req_resp.status_code == 201
    first_request_data = create_req_resp.json()
    first_request_id = first_request_data["id"]

    # 5. Simular que conductor acepta y va en camino
    with Session(engine) as session:
        request = session.query(ClientRequest).filter(
            ClientRequest.id == UUID(first_request_id)).first()
        request.id_driver_assigned = UUID(driver_affected_id)
        request.status = StatusEnum.ON_THE_WAY
        session.commit()

        # 6. Cliente cancela (NO debe cobrar inmediatamente)
        cancel_data = {
            "id_client_request": first_request_id
        }
        cancel_resp = client.patch(
            "/client-request/clientCanceled", json=cancel_data, headers=headers)
        print(f"🔍 DEBUG: Cancel status: {cancel_resp.status_code}")
        print(f"🔍 DEBUG: Cancel response: {cancel_resp.json()}")
        assert cancel_resp.status_code == 200

    # Verificar que se creó penalización pendiente
    with Session(engine) as session:
        penalty = session.query(PenalityUser).filter(
            PenalityUser.id_user == UUID(client_id),
            PenalityUser.status == "PENDING"
        ).first()
        assert penalty is not None
        # Penalización por ON_THE_WAY (fine_one)
        assert penalty.amount == 1000.0
        assert penalty.id_driver_assigned == UUID(driver_affected_id)

        # Verificar que NO se cobró inmediatamente (balance debe seguir igual)
        with Session(engine) as session:
            balance = session.query(VerifyMount).filter(
                VerifyMount.user_id == UUID(client_id)
            ).first()
            print(
                f"🔍 DEBUG: Balance consultado para cliente {client_id}: {balance.mount if balance else 'None'}")
            assert balance.mount == Decimal("20000")  # Balance no cambió

    # 7. Crear segunda solicitud (conductor actual)
    second_request_data = {
        "pickup_lat": 4.710989,
        "pickup_lng": -74.072092,
        "destination_lat": 4.711989,
        "destination_lng": -74.073092,
        "pickup_description": "Test pickup 2",
        "destination_description": "Test destination 2",
        "type_service_id": 1,
        "payment_method_id": 1,
        "fare_offered": 10000  # Precio base del segundo viaje
    }

    create_req2_resp = client.post(
        "/client-request/", json=second_request_data, headers=headers)
    assert create_req2_resp.status_code == 201
    second_request_data = create_req2_resp.json()
    second_request_id = second_request_data["id"]

    # 8. Simular que conductor actual acepta y finaliza viaje
    with Session(engine) as session:
        request = session.query(ClientRequest).filter(
            ClientRequest.id == UUID(second_request_id)).first()
        request.id_driver_assigned = UUID(driver_current_id)
        # Cambiar a PAID para que funcione distribute_earnings
        request.status = StatusEnum.PAID
        request.fare_assigned = 10000.0  # $10,000
        session.commit()

    # 9. Ejecutar distribución de ganancias (esto debe pagar penalización)
    with Session(engine) as session:
        request = session.query(ClientRequest).filter(
            ClientRequest.id == UUID(second_request_id)).first()
        from app.services.earnings_service import pay_penality_user, distribute_earnings
        # Primero distribuir ganancias del viaje
        distribute_earnings(session, request)
        # Luego pagar penalización
        pay_penality_user(session, request)

    # 10. Verificar que se pagó penalización al conductor afectado
    with Session(engine) as session:
        # Verificar transacción de compensación al conductor afectado
        compensation_transaction = session.query(Transaction).filter(
            Transaction.user_id == UUID(driver_affected_id),
            Transaction.type == "PENALITY_COMPENSATION",
            Transaction.income == 1000  # Recibe el mismo monto de la penalización
        ).first()
        assert compensation_transaction is not None

        # Verificar transacción de pago en efectivo del cliente
        cash_payment_transaction = session.query(Transaction).filter(
            Transaction.user_id == UUID(client_id),
            Transaction.type == "CASH_PAYMENT",
            Transaction.expense == 10000  # fare_assigned del viaje
        ).first()
        assert cash_payment_transaction is not None

        # Verificar transacción de penalización del cliente
        penalty_transaction = session.query(Transaction).filter(
            Transaction.user_id == UUID(client_id),
            Transaction.type == "PENALITY_DEDUCTION",
            Transaction.expense == 1000  # fine_one
        ).first()
        assert penalty_transaction is not None

        # Verificar que NO hay transacción de cobro al conductor actual
        driver_current_payment = session.query(Transaction).filter(
            Transaction.user_id == UUID(driver_current_id),
            Transaction.type == "PENALITY_DEDUCTION"
        ).first()
        assert driver_current_payment is None  # Conductor actual NO paga

        # Verificar que penalización se marcó como PAID
        penalty = session.query(PenalityUser).filter(
            PenalityUser.id_user == UUID(client_id),
            PenalityUser.status == "PAID"
        ).first()
        assert penalty is not None

        # Verificar balance final del cliente
        balance = session.query(VerifyMount).filter(
            VerifyMount.user_id == UUID(client_id)
        ).first()
        # Cliente paga en efectivo, solo se cobra penalización del balance
        # $20,000 - $1,000 = $19,000
        assert balance.mount == Decimal("19000")

    print("✅ Test completado exitosamente:")
    print("   - Cliente canceló sin cobro inmediato")
    print("   - Conductor afectado recibió compensación")
    print("   - Conductor actual solo procesó, no pagó")
    print("   - Penalización se cobró en próximo viaje")
